import os
import json
import time
import math
import logging
from datetime import datetime, timezone, timedelta
import requests
import pandas as pd
import numpy as np
import yfinance as yf

# ==========================================================
# [OPTIONS MTF MASTER PRO — SNIPER (NIFTY + SENSEX)]
# Bot 4 ke saare strategies + SMC + 25+ Candlesticks
# 95%+ Confidence | 4/4 MTF | Premium Zone: ₹20 – ₹200 (ATM/ITM/OTM)
# ==========================================================
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
TELEGRAM_CHAT_ID   = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()
STATE_FILE         = "options_mtf_sniper_state.json"

# --- SNIPER RISK & DAILY LIMIT ---
MAX_DAILY_SIGNALS  = 6
COOLDOWN_MINUTES   = 60          # Same index par 1 ghante cooldown
MIN_CONFIDENCE     = 95          # Strict 95%+ filter
SL_ATR_MULT        = 2.0         # Option SL proxy using spot ATR & delta
TP_R_MULTS         = (1.5, 2.5, 3.5)
MIN_VOL_SPIKE      = 1.50        # Volume spike >= 1.5x avg (indices par volume unavailable ho to auto-skip)

# --- PREMIUM ZONE (₹20 se ₹200 tak) ---
MIN_PREMIUM        = 20.0
MAX_PREMIUM        = 200.0
IDEAL_PREMIUM      = 95.0        # Iske sabse kareeb wala ATM / ITM / OTM strike pick karega
RISK_FREE_RATE     = 0.065

# --- INDICES CONFIG ---
INDICES = {
    "NIFTY": {
        "symbol": "^NSEI",
        "step": 50,
        "lot_size": 75,
        "expiry_weekday": 1,     # 1 = Tuesday (NSE schedule ke hisaab se adjust kar sakte hain)
    },
    "SENSEX": {
        "symbol": "^BSESN",
        "step": 100,
        "lot_size": 20,
        "expiry_weekday": 4,     # 4 = Friday / 3 = Thursday (exchange schedule ke hisaab se)
    },
}

IST = timezone(timedelta(hours=5, minutes=30))


# ==========================================================
# STATE & TELEGRAM HELPERS
# ==========================================================
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"date": "", "sent_today": 0, "cooldowns": {}}

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def send_telegram(msg: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logging.warning("Telegram credentials missing! Printing signal:\n%s", msg)
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML"}
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code == 200:
            return True
        logging.error("Telegram error %s: %s", r.status_code, r.text)
    except Exception as e:
        logging.error("Telegram exception: %s", e)
    return False

def is_market_hours(now_ist):
    if now_ist.weekday() >= 5:
        return False
    mins = now_ist.hour * 60 + now_ist.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


# ==========================================================
# EXPIRY, VIX & BLACK-SCHOLES (ATM / ITM / OTM ₹20–₹200)
# ==========================================================
def next_expiry(now_ist, target_weekday):
    days_ahead = (target_weekday - now_ist.weekday()) % 7
    if days_ahead == 0 and (now_ist.hour > 15 or (now_ist.hour == 15 and now_ist.minute >= 30)):
        days_ahead = 7
    return (now_ist + timedelta(days=days_ahead)).date()

def get_india_vix_iv():
    try:
        v = yf.download("^INDIAVIX", period="5d", interval="15m", progress=False)
        if v is not None and not v.empty:
            if isinstance(v.columns, pd.MultiIndex):
                v.columns = v.columns.get_level_values(0)
            val = float(v["Close"].iloc[-1])
            return max(0.08, min(0.45, val / 100.0))
    except Exception:
        pass
    return 0.14

def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def norm_pdf(x):
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)

def bs_option(spot, strike, t_years, iv, opt_type="CE", r=RISK_FREE_RATE):
    t_years = max(t_years, 1e-5)
    iv = max(iv, 0.05)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * math.sqrt(t_years))
    d2 = d1 - iv * math.sqrt(t_years)
    if opt_type == "CE":
        price = spot * norm_cdf(d1) - strike * math.exp(-r * t_years) * norm_cdf(d2)
        delta = norm_cdf(d1)
        theta = (-(spot * norm_pdf(d1) * iv) / (2.0 * math.sqrt(t_years)) - r * strike * math.exp(-r * t_years) * norm_cdf(d2)) / 365.0
    else:
        price = strike * math.exp(-r * t_years) * norm_cdf(-d2) - spot * norm_cdf(-d1)
        delta = norm_cdf(d1) - 1.0
        theta = (-(spot * norm_pdf(d1) * iv) / (2.0 * math.sqrt(t_years)) + r * strike * math.exp(-r * t_years) * norm_cdf(-d2)) / 365.0
    gamma = norm_pdf(d1) / (spot * iv * math.sqrt(t_years))
    return {
        "price": round(max(price, 0.5), 1),
        "delta": round(abs(delta), 3),
        "gamma": round(gamma, 5),
        "theta": round(theta, 2),
    }

def pick_best_strike(spot, exp_date, now_ist, iv, step, opt_type):
    atm = int(round(spot / step) * step)
    dte_days = max((exp_date - now_ist.date()).days, 0) + (max(0.0, 15.5 - (now_ist.hour + now_ist.minute / 60.0)) / 24.0)
    t_years = max(dte_days / 365.0, 1.0 / (365.0 * 24.0))

    best = None
    # Check ITM, ATM, and OTM strikes
    for k in range(-12, 13):
        strike = atm + k * step
        if k == 0:
            moneyness = "ATM"
        elif (opt_type == "CE" and k < 0) or (opt_type == "PE" and k > 0):
            moneyness = "ITM"
        else:
            moneyness = "OTM"

        g = bs_option(spot, strike, t_years, iv, opt_type=opt_type)
        if MIN_PREMIUM <= g["price"] <= MAX_PREMIUM:
            if best is None or abs(g["price"] - IDEAL_PREMIUM) < abs(best["price"] - IDEAL_PREMIUM):
                best = {"strike": strike, "moneyness": moneyness, **g}
    return best


# ==========================================================
# DATA FETCH (YAHOO FINANCE MULTI-TIMEFRAME)
# ==========================================================
def fetch_df(symbol, period, interval):
    try:
        df = yf.download(symbol, period=period, interval=interval, progress=False, auto_adjust=True)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)
        df = df[["open", "high", "low", "close", "volume"]].dropna()
        if len(df) < 55:
            return None
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)
        return df
    except Exception as e:
        logging.debug("Fetch failed %s %s: %s", symbol, interval, e)
        return None


# ==========================================================
# CORE INDICATORS (EXACT BOT 4 LOGIC)
# ==========================================================
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

    df["ema9"]  = c.ewm(span=9, adjust=False).mean()
    df["ema10"] = c.ewm(span=10, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = (100 - (100 / (1 + rs))).fillna(50)

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

    plus_dm = (h - h.shift(1)).clip(lower=0)
    minus_dm = (l.shift(1) - l).clip(lower=0)
    plus_dm = np.where(plus_dm > minus_dm, plus_dm, 0.0)
    minus_dm = np.where(minus_dm > plus_dm, minus_dm, 0.0)
    tr14 = tr.ewm(alpha=1/14, adjust=False).mean().replace(0, np.nan)
    pdi = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / tr14
    mdi = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / tr14
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean().fillna(0)

    # Index volume zero hone par typical price EMA as VWAP fallback
    tp = (h + l + c) / 3.0
    if v.sum() > 0:
        df["vwap"] = (tp * v).rolling(48).sum() / v.rolling(48).sum().replace(0, np.nan)
        df["vol_ma"] = v.rolling(20).mean()
        df["vol_ratio"] = v / df["vol_ma"].replace(0, np.nan)
    else:
        df["vwap"] = tp.rolling(48).mean()
        df["vol_ma"] = 1.0
        df["vol_ratio"] = 1.6  # Neutral pass when exchange index feed has no volume

    df["res20"] = h.shift(1).rolling(20).max()
    df["sup20"] = l.shift(1).rolling(20).min()
    return df


# ==========================================================
# ALL CANDLESTICK PATTERNS (EXACT BOT 4 LOGIC)
# ==========================================================
def detect_candlesticks(df: pd.DataFrame):
    bull, bear, neutral = [], [], []
    if len(df) < 5:
        return bull, bear, neutral

    c1, c2, c3 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
    def body(x): return abs(x["close"] - x["open"])
    def rng(x):  return max(x["high"] - x["low"], 1e-12)
    def uwick(x): return x["high"] - max(x["open"], x["close"])
    def lwick(x): return min(x["open"], x["close"]) - x["low"]
    def is_bull(x): return x["close"] > x["open"]
    def is_bear(x): return x["close"] < x["open"]

    b1, r1, uw1, lw1 = body(c1), rng(c1), uwick(c1), lwick(c1)
    b2, r2 = body(c2), rng(c2)
    b3, r3 = body(c3), rng(c3)

    if b1 <= r1 * 0.12:
        if lw1 >= r1 * 0.60 and uw1 <= r1 * 0.15: bull.append("Dragonfly Doji [BUY]")
        elif uw1 >= r1 * 0.60 and lw1 <= r1 * 0.15: bear.append("Gravestone Doji [SELL]")
        else: neutral.append("Doji [WAIT]")
    elif b1 <= r1 * 0.25 and uw1 >= r1 * 0.30 and lw1 >= r1 * 0.30:
        neutral.append("Spinning Top [WAIT]")

    if lw1 >= 2.0 * max(b1, r1 * 0.05) and uw1 <= r1 * 0.20:
        bull.append("Hammer [BUY]")
        if is_bear(c1) and c1["close"] > c2["high"] * 0.995: bear.append("Hanging Man [SELL]")
    if uw1 >= 2.0 * max(b1, r1 * 0.05) and lw1 <= r1 * 0.20:
        bear.append("Shooting Star [SELL]")
        if is_bull(c1) and c1["low"] < c2["low"] * 1.005: bull.append("Inverted Hammer [BUY]")

    if b1 >= r1 * 0.80:
        if is_bull(c1): bull.append("Bullish Marubozu [BUY]")
        elif is_bear(c1): bear.append("Bearish Marubozu [SELL]")

    if is_bull(c1) and lw1 <= r1 * 0.05 and b1 >= r1 * 0.65: bull.append("Bullish Belt Hold [BUY]")
    if is_bear(c1) and uw1 <= r1 * 0.05 and b1 >= r1 * 0.65: bear.append("Bearish Belt Hold [SELL]")

    if is_bear(c2) and is_bull(c1) and c1["open"] <= c2["close"] and c1["close"] >= c2["open"]: bull.append("Bullish Engulfing [BUY]")
    if is_bull(c2) and is_bear(c1) and c1["open"] >= c2["close"] and c1["close"] <= c2["open"]: bear.append("Bearish Engulfing [SELL]")
    if is_bear(c2) and is_bull(c1) and c1["open"] >= c2["close"] and c1["close"] <= c2["open"]: bull.append("Bullish Harami [BUY]")
    if is_bull(c2) and is_bear(c1) and c1["open"] <= c2["close"] and c1["close"] >= c2["open"]: bear.append("Bearish Harami [SELL]")

    mid2 = (c2["open"] + c2["close"]) / 2.0
    if is_bear(c2) and is_bull(c1) and c1["open"] < c2["close"] and c1["close"] > mid2 and c1["close"] < c2["open"]: bull.append("Piercing Line [BUY]")
    if is_bull(c2) and is_bear(c1) and c1["open"] > c2["close"] and c1["close"] < mid2 and c1["close"] > c2["open"]: bear.append("Dark Cloud Cover [SELL]")

    tol = c1["close"] * 0.0015
    if abs(c1["low"] - c2["low"]) <= tol and is_bear(c2) and is_bull(c1): bull.append("Tweezer Bottom [BUY]")
    if abs(c1["high"] - c2["high"]) <= tol and is_bull(c2) and is_bear(c1): bear.append("Tweezer Top [SELL]")

    if is_bear(c2) and is_bull(c1) and b1 >= r1 * 0.65 and c1["open"] > c2["open"]: bull.append("Bullish Kicker [BUY]")
    if is_bull(c2) and is_bear(c1) and b1 >= r1 * 0.65 and c1["open"] < c2["open"]: bear.append("Bearish Kicker [SELL]")

    if is_bear(c3) and b3 >= r3 * 0.5 and b2 <= r2 * 0.35 and is_bull(c1) and c1["close"] > (c3["open"] + c3["close"]) / 2:
        bull.append("Morning Star Power [BUY]" if c1["close"] > c3["high"] else "Morning Star [BUY]")
    if is_bull(c3) and b3 >= r3 * 0.5 and b2 <= r2 * 0.35 and is_bear(c1) and c1["close"] < (c3["open"] + c3["close"]) / 2:
        bear.append("Evening Star [SELL]")

    if is_bull(c3) and is_bull(c2) and is_bull(c1) and c1["close"] > c2["close"] > c3["close"] and b1 >= r1 * 0.55 and b2 >= r2 * 0.55:
        bull.append("Three White Soldiers [BUY]")
    if is_bear(c3) and is_bear(c2) and is_bear(c1) and c1["close"] < c2["close"] < c3["close"] and b1 >= r1 * 0.55 and b2 >= r2 * 0.55:
        bear.append("Three Black Crows [SELL]")

    if is_bear(c3) and is_bull(c2) and c2["open"] >= c3["close"] and c2["close"] <= c3["open"] and is_bull(c1) and c1["close"] > c3["open"]:
        bull.append("Three Inside Up [BUY]")
    if is_bull(c3) and is_bear(c2) and c2["open"] <= c3["close"] and c2["close"] >= c3["open"] and is_bear(c1) and c1["close"] < c3["open"]:
        bear.append("Three Inside Down [SELL]")

    return bull, bear, neutral


# ==========================================================
# SMC ENGINE (BOS, FVG, OB, LIQUIDITY SWEEP, TBS, FIB 61.8%)
# ==========================================================
def analyze_smc(df: pd.DataFrame):
    tags_bull, tags_bear = [], []
    if len(df) < 30:
        return tags_bull, tags_bear

    last, prev, p2 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
    sw_high = df["high"].iloc[-22:-3].max()
    sw_low  = df["low"].iloc[-22:-3].min()

    if last["close"] > sw_high: tags_bull.append("Bullish BOS")
    if last["close"] < sw_low:  tags_bear.append("Bearish BOS")

    if last["low"] < sw_low and last["close"] > sw_low: tags_bull.append("SSL Sweep / TBS [BUY]")
    if last["high"] > sw_high and last["close"] < sw_high: tags_bear.append("BSL Sweep / TBS [SELL]")

    if p2["high"] < last["low"]: tags_bull.append("Bullish FVG")
    if p2["low"] > last["high"]: tags_bear.append("Bearish FVG")

    avg_rng = (df["high"] - df["low"]).iloc[-15:-2].mean()
    if prev["close"] < prev["open"] and last["close"] > last["open"] and (last["close"] - last["open"]) > 1.2 * avg_rng:
        tags_bull.append("Bullish OB / Demand")
    if prev["close"] > prev["open"] and last["close"] < last["open"] and (last["open"] - last["close"]) > 1.2 * avg_rng:
        tags_bear.append("Bearish OB / Supply")

    rng_hl = max(sw_high - sw_low, 1e-12)
    fib_618_bull = sw_high - 0.618 * rng_hl
    fib_618_bear = sw_low + 0.618 * rng_hl
    if abs(last["close"] - fib_618_bull) / last["close"] < 0.008 and last["close"] > last["open"]:
        tags_bull.append("Fib 61.8% Support")
    if abs(last["close"] - fib_618_bear) / last["close"] < 0.008 and last["close"] < last["open"]:
        tags_bear.append("Fib 61.8% Resistance")

    return tags_bull, tags_bear


# ==========================================================
# MULTI-TIMEFRAME TREND CHECK (1h / 30m / 15m / 5m)
# ==========================================================
def get_tf_bias(df: pd.DataFrame) -> int:
    last = df.iloc[-2]
    bull_pts = (
        int(last["ema9"] > last["ema15"]) +
        int(last["ema10"] > last["ema21"]) +
        int(last["close"] > last["ema50"]) +
        int(last["close"] > last["vwap"])
    )
    if bull_pts >= 3: return 1
    if bull_pts <= 1: return -1
    return 0


def analyze_index(name: str, cfg: dict, now_ist, iv: float):
    sym = cfg["symbol"]
    d5  = fetch_df(sym, "5d", "5m")
    d15 = fetch_df(sym, "1mo", "15m")
    d30 = fetch_df(sym, "1mo", "30m")
    d1h = fetch_df(sym, "2mo", "60m")
    if any(x is None for x in (d5, d15, d30, d1h)):
        return None

    dfs = {"1h": add_indicators(d1h), "30m": add_indicators(d30), "15m": add_indicators(d15), "5m": add_indicators(d5)}
    biases = {tf: get_tf_bias(dfs[tf]) for tf in ["1h", "30m", "15m", "5m"]}
    bull_align = sum(1 for v in biases.values() if v == 1)
    bear_align = sum(1 for v in biases.values() if v == -1)

    if bull_align == 4:
        is_long, align_score = True, 4
    elif bear_align == 4:
        is_long, align_score = False, 4
    else:
        return None

    last = dfs["5m"].iloc[-2]
    if last["adx"] < 18 or last["vol_ratio"] < MIN_VOL_SPIKE:
        return None

    bull_cd, bear_cd, _ = detect_candlesticks(dfs["5m"])
    smc_bull, smc_bear = analyze_smc(dfs["5m"])
    if is_long and not (bull_cd and smc_bull): return None
    if (not is_long) and not (bear_cd and smc_bear): return None

    rec = dfs["5m"].iloc[-11:-1]
    if rec["volume"].sum() > 0:
        buy_vol = rec.loc[rec["close"] >= rec["open"], "volume"].sum()
        buy_pct = round(100 * buy_vol / rec["volume"].sum(), 1)
    else:
        buy_pct = round(100 * (rec["close"] >= rec["open"]).mean(), 1)
    sell_pct = round(100 - buy_pct, 1)

    score = 50 + align_score * 7  # 78 base
    if is_long:
        if last["ema9"] > last["ema15"] and last["close"] > last["vwap"]: score += 6
        if 48 < last["rsi"] < 72: score += 4
        if last["macd"] > last["macd_sig"]: score += 4
        if bull_cd: score += 6
        if smc_bull: score += 6
        if buy_pct >= 55: score += 4
        patterns_str, smc_str = ", ".join(bull_cd[:2]), ", ".join(smc_bull[:2])
        opt_type, side = "CE", "BUY CALL (CE) 🟢"
    else:
        if last["ema9"] < last["ema15"] and last["close"] < last["vwap"]: score += 6
        if 28 < last["rsi"] < 52: score += 4
        if last["macd"] < last["macd_sig"]: score += 4
        if bear_cd: score += 6
        if smc_bear: score += 6
        if sell_pct >= 55: score += 4
        patterns_str, smc_str = ", ".join(bear_cd[:2]), ", ".join(smc_bear[:2])
        opt_type, side = "PE", "BUY PUT (PE) 🔴"

    confidence = min(int(score), 98)
    if confidence < MIN_CONFIDENCE:
        return None

    spot = float(last["close"])
    atr_spot = float(last["atr"])
    exp_date = next_expiry(now_ist, cfg["expiry_weekday"])
    pick = pick_best_strike(spot, exp_date, now_ist, iv, cfg["step"], opt_type)
    if not pick:
        return None

    entry = pick["price"]
    opt_risk = max(round(atr_spot * SL_ATR_MULT * max(pick["delta"], 0.15), 1), 3.0)
    sl  = round(max(1.0, entry - opt_risk), 1)
    tp1 = round(entry + opt_risk * TP_R_MULTS[0], 1)
    tp2 = round(entry + opt_risk * TP_R_MULTS[1], 1)
    tp3 = round(entry + opt_risk * TP_R_MULTS[2], 1)

    return {
        "index": name,
        "opt_type": opt_type,
        "side": side,
        "spot": round(spot, 1),
        "expiry": exp_date.strftime("%d-%b-%Y"),
        "exp_code": exp_date.strftime("%d%b%y").upper(),
        "strike": pick["strike"],
        "moneyness": pick["moneyness"],
        "entry": entry,
        "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "risk_pts": opt_risk,
        "delta": pick["delta"],
        "theta": pick["theta"],
        "lot_size": cfg["lot_size"],
        "confidence": confidence,
        "patterns": patterns_str,
        "smc": smc_str,
        "adx": round(float(last["adx"]), 1),
        "rsi": round(float(last["rsi"]), 1),
        "buy_pct": buy_pct, "sell_pct": sell_pct,
        "sup": round(float(last["sup20"]), 1),
        "res": round(float(last["res20"]), 1),
    }


def main():
    now_ist = datetime.now(IST)
    if not is_market_hours(now_ist):
        logging.info("Market closed (%s IST). Skipping.", now_ist.strftime("%H:%M"))
        return

    state = load_state()
    today_ist = now_ist.strftime("%Y-%m-%d")
    if state.get("date") != today_ist:
        state["date"] = today_ist
        state["sent_today"] = 0

    if state["sent_today"] >= MAX_DAILY_SIGNALS:
        logging.info("Daily Sniper limit (%d) reached. Skipping.", MAX_DAILY_SIGNALS)
        return

    iv = get_india_vix_iv()
    now_ts = time.time()
    for name, cfg in INDICES.items():
        if state["sent_today"] >= MAX_DAILY_SIGNALS:
            break
        if (now_ts - state["cooldowns"].get(name, 0)) < COOLDOWN_MINUTES * 60:
            continue

        s = analyze_index(name, cfg, now_ist, iv)
        if not s:
            logging.info("[%s] No 95%%+ MTF+SMC setup right now.", name)
            continue

        strike_sym = f"{s['index']}{s['exp_code']}{s['strike']}{s['opt_type']}"
        msg = (
            f"<b>[OPTIONS MTF MASTER PRO — SNIPER]</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<b>Index:</b> {s['index']} | <b>Signal:</b> {s['side']}\n"
            f"<b>Confidence:</b> {s['confidence']}% | MTF: 4/4 (1h/30m/15m/5m)\n"
            f"<b>Spot:</b> <code>{s['spot']}</code> | <b>Expiry:</b> {s['expiry']}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<b>Strike ({s['moneyness']}):</b> <code>{strike_sym}</code>\n"
            f"<b>Est. Entry (₹20–₹200):</b> <code>₹{s['entry']}</code>\n"
            f"<b>SL (2.0x ATR):</b> <code>₹{s['sl']}</code> (-{s['risk_pts']} pts | ~ -₹{round(s['risk_pts']*s['lot_size'])})\n"
            f"<b>TP1 (1.5R):</b> <code>₹{s['tp1']}</code> (~ +₹{round(s['risk_pts']*TP_R_MULTS[0]*s['lot_size'])}) → SL to Entry\n"
            f"<b>TP2 (2.5R):</b> <code>₹{s['tp2']}</code> (~ +₹{round(s['risk_pts']*TP_R_MULTS[1]*s['lot_size'])})\n"
            f"<b>TP3 (3.5R):</b> <code>₹{s['tp3']}</code> (~ +₹{round(s['risk_pts']*TP_R_MULTS[2]*s['lot_size'])})\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<b>Candle Pattern:</b> {s['patterns']}\n"
            f"<b>SMC Setup:</b> {s['smc']}\n"
            f"<b>S/R Zone:</b> Sup <code>{s['sup']}</code> | Res <code>{s['res']}</code>\n"
            f"<b>ADX:</b> {s['adx']} | <b>RSI:</b> {s['rsi']} | <b>Pressure:</b> Buy {s['buy_pct']}% / Sell {s['sell_pct']}%\n"
            f"<b>Greeks:</b> Delta {s['delta']} | Theta ₹{s['theta']}/day\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<i>Sniper #{state['sent_today']+1}/{MAX_DAILY_SIGNALS} • {now_ist.strftime('%d-%b-%Y %I:%M %p IST')} (Check live option price before entry)</i>"
        )
        if send_telegram(msg):
            state["sent_today"] += 1
            state["cooldowns"][name] = now_ts
            logging.info("Sent Option Sniper signal: %s (%d%%)", strike_sym, s["confidence"])

    save_state(state)


if __name__ == "__main__":
    main()
