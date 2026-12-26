import os
import json
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import pandas as pd
import numpy as np
import yfinance as yf

# ==============================================================================
# JS OPTIONS MASTER BOT — NIFTY 50 & SENSEX (ATM / ITM / OTM)
# 64-Page Book + 88 Charts (SMC + Indicators + Patterns + 95+ Score Engine)
# No Broker API Required (yfinance + Black-Scholes Est. Premium + Telegram)
# ==============================================================================

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()

STATE_FILE = "options_master_state.json"
IST = ZoneInfo("Asia/Kolkata")

MIN_CONFIDENCE_SCORE = 95        # Sirf 95+ elite setups
COOLDOWN_MINUTES = 180           # Same index 3 ghante repeat nahi hoga
MAX_TRADES_PER_DAY = 4           # Roj max 4 confirm trades
FORCE_RUN = False                # Test karna ho to True karein (market hours bypass)

INDICES = {
    "NIFTY":  {"ticker": "^NSEI",  "step": 50,  "lot": 75, "iv": 0.14},
    "SENSEX": {"ticker": "^BSESN", "step": 100, "lot": 20, "iv": 0.15},
}


# ==========================================
# 1. HELPERS, MARKET HOURS & STATE
# ==========================================
def now_ist() -> datetime:
    return datetime.now(IST)


def is_market_open() -> bool:
    if FORCE_RUN:
        return True
    dt = now_ist()
    if dt.weekday() >= 5:  # Sat/Sun closed
        return False
    mins = dt.hour * 60 + dt.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def load_state():
    today = now_ist().strftime("%Y-%m-%d")
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                data = json.load(f)
                data.setdefault("cooldowns", {})
                data.setdefault("daily_date", today)
                data.setdefault("daily_count", 0)
                if data["daily_date"] != today:
                    data["daily_date"] = today
                    data["daily_count"] = 0
                return data
        except Exception:
            pass
    return {"cooldowns": {}, "daily_date": today, "daily_count": 0}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def send_telegram_alert(message: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }
    try:
        r = requests.post(url, json=payload, timeout=10)
        return r.json()
    except Exception as e:
        print(f"Telegram Error: {e}")
        return None


# ==========================================
# 2. BLACK-SCHOLES OPTION PRICING & DELTA
# ==========================================
def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price_and_delta(S: float, K: float, T_days: float = 3.0, r: float = 0.068, sigma: float = 0.14, opt_type: str = "CE"):
    T = max(T_days / 365.0, 1e-4)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if opt_type == "CE":
        price = S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)
        delta = norm_cdf(d1)
    else:
        price = K * math.exp(-r * T) * norm_cdf(-d2) - S * norm_cdf(-d1)
        delta = abs(norm_cdf(d1) - 1.0)
    return max(price, 1.0), round(delta, 2)


def build_strike_plan(spot: float, step: int, sigma: float, direction: str, spot_risk: float):
    atm = int(round(spot / step) * step)
    opt_type = "CE" if direction == "BUY" else "PE"

    if opt_type == "CE":
        strikes = {"ITM": atm - step, "ATM": atm, "OTM": atm + step}
    else:
        strikes = {"ITM": atm + step, "ATM": atm, "OTM": atm - step}

    lines = []
    for label, strike in strikes.items():
        prem, delta = bs_price_and_delta(spot, strike, T_days=3.0, sigma=sigma, opt_type=opt_type)
        opt_risk = max(prem * 0.25, spot_risk * delta)  # protected SL estimate
        opt_sl = max(1.0, prem - opt_risk)
        opt_t1 = prem + opt_risk * 1.5
        opt_t2 = prem + opt_risk * 2.5
        opt_t3 = prem + opt_risk * 3.5
        lines.append(
            f"• *{label} {strike} {opt_type}* (Est. ₹{prem:.1f} | Δ {delta})\n"
            f"  SL: `₹{opt_sl:.1f}` | T1: `₹{opt_t1:.1f}` | T2: `₹{opt_t2:.1f}` | T3: `₹{opt_t3:.1f}`"
        )
    return "\n".join(lines)


# ==========================================
# 3. DATA FETCHER (yfinance)
# ==========================================
def fetch_candles(ticker: str, interval: str, period: str):
    try:
        df = yf.download(ticker, interval=interval, period=period, progress=False, auto_adjust=False)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0].lower() for c in df.columns]
        else:
            df.columns = [c.lower() for c in df.columns]
        df = df[["open", "high", "low", "close", "volume"]].dropna().reset_index(drop=True)
        if len(df) >= 60:
            return df
    except Exception as e:
        print(f"yfinance Error ({ticker} {interval}): {e}")
    return None


# ==========================================
# 4. INDICATORS, SMC, PATTERNS & CANDLES
# ==========================================
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema20"] = c.ewm(span=20, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    df["ema200"] = c.ewm(span=200, adjust=False).mean()

    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    tp = (h + l + c) / 3.0
    rmf = tp * v
    pos_mf = np.where(tp > tp.shift(1), rmf, 0.0)
    neg_mf = np.where(tp < tp.shift(1), rmf, 0.0)
    mfr = pd.Series(pos_mf, index=df.index).rolling(14).sum() / pd.Series(neg_mf, index=df.index).rolling(14).sum().replace(0, np.nan)
    df["mfi"] = 100 - (100 / (1 + mfr))

    # Supertrend (10, 3)
    hl2 = (h + l) / 2.0
    st_atr = tr.ewm(alpha=1 / 10, adjust=False).mean()
    upper = hl2 + 3.0 * st_atr
    lower = hl2 - 3.0 * st_atr
    st_dir = np.ones(len(df))
    for i in range(1, len(df)):
        if c.iloc[i] > upper.iloc[i - 1]:
            st_dir[i] = 1
        elif c.iloc[i] < lower.iloc[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]
    df["st_dir"] = st_dir
    return df


def get_trend(df: pd.DataFrame) -> str:
    last = df.iloc[-2]
    if last["close"] > last["ema20"] and last["ema20"] > last["ema50"]:
        return "BULLISH"
    if last["close"] < last["ema20"] and last["ema20"] < last["ema50"]:
        return "BEARISH"
    return "NEUTRAL"


def analyze_smc(df: pd.DataFrame):
    last = df.iloc[-2]
    recent_high = float(df["high"].iloc[-25:-2].max())
    recent_low = float(df["low"].iloc[-25:-2].min())

    sweep_bull = (last["low"] < recent_low) and (last["close"] > recent_low)
    sweep_bear = (last["high"] > recent_high) and (last["close"] < recent_high)
    fvg_bull = df["low"].iloc[-2] > df["high"].iloc[-4]
    fvg_bear = df["high"].iloc[-2] < df["low"].iloc[-4]

    rng = max(recent_high - recent_low, 1e-12)
    eq = recent_low + 0.5 * rng
    bos_bull = last["close"] > float(df["high"].iloc[-12:-2].max())
    bos_bear = last["close"] < float(df["low"].iloc[-12:-2].min())

    sr_buy = abs(last["low"] - recent_low) / max(recent_low, 1e-12) <= 0.004 and last["close"] > last["open"]
    sr_sell = abs(last["high"] - recent_high) / max(recent_high, 1e-12) <= 0.004 and last["close"] < last["open"]

    return {
        "sweep_bull": sweep_bull, "sweep_bear": sweep_bear,
        "fvg_bull": fvg_bull, "fvg_bear": fvg_bear,
        "in_discount": last["close"] <= eq, "in_premium": last["close"] >= eq,
        "bos_bull": bos_bull, "bos_bear": bos_bear,
        "sr_buy": sr_buy, "sr_sell": sr_sell
    }


def detect_chart_patterns(df: pd.DataFrame):
    bull_p, bear_p = [], []
    if len(df) < 35:
        return bull_p, bear_p

    win = df.iloc[-32:-2]
    h_vals, l_vals = win["high"].values, win["low"].values
    c_last, c_prev = float(df["close"].iloc[-2]), float(df["close"].iloc[-3])
    x = np.arange(len(win))
    h_slope = np.polyfit(x, h_vals, 1)[0]
    l_slope = np.polyfit(x, l_vals, 1)[0]

    h1, h2 = float(np.max(h_vals[:15])), float(np.max(h_vals[15:]))
    l1, l2 = float(np.min(l_vals[:15])), float(np.min(l_vals[15:]))
    if abs(h1 - h2) / max(h1, 1e-12) < 0.003 and c_last < c_prev:
        bear_p.append("Double Top (M)")
    if abs(l1 - l2) / max(l1, 1e-12) < 0.003 and c_last > c_prev:
        bull_p.append("Double Bottom (W)")
    if h_slope < 0 and l_slope < 0 and c_last > float(win["high"].iloc[-1]):
        bull_p.append("Falling Wedge / Bull Flag BO")
    if h_slope > 0 and l_slope > 0 and c_last < float(win["low"].iloc[-1]):
        bear_p.append("Rising Wedge / Bear Flag BD")
    if h_slope < 0 and l_slope > 0:
        if c_last > float(win["high"].iloc[-1]):
            bull_p.append("Bullish Pennant BO")
        elif c_last < float(win["low"].iloc[-1]):
            bear_p.append("Bearish Pennant BD")

    mc = df.iloc[-7]
    inside = df.iloc[-6:-2]
    if (inside["high"].max() <= mc["high"]) and (inside["low"].min() >= mc["low"]):
        if c_last > mc["high"]:
            bull_p.append("Master Candle BO")
        elif c_last < mc["low"]:
            bear_p.append("Master Candle BD")
    return bull_p, bear_p


def detect_candlesticks(df: pd.DataFrame):
    c1, c2, c3 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
    def body(x): return max(abs(x["close"] - x["open"]), 1e-12)
    def rng(x): return max(x["high"] - x["low"], 1e-12)
    def uwick(x): return x["high"] - max(x["open"], x["close"])
    def lwick(x): return min(x["open"], x["close"]) - x["low"]
    def bull(x): return x["close"] > x["open"]
    def bear(x): return x["close"] < x["open"]

    b1, r1, uw1, lw1 = body(c1), rng(c1), uwick(c1), lwick(c1)
    b2, r2, b3, r3 = body(c2), rng(c2), body(c3), rng(c3)

    if (b1 / r1 <= 0.15) and (uw1 >= r1 * 0.25) and (lw1 >= r1 * 0.25):
        return [], []

    bull_c, bear_c = [], []
    if lw1 >= 2.0 * b1 and uw1 <= r1 * 0.25 and bull(c1): bull_c.append("Hammer/Pin Bar")
    if bull(c1) and b1 / r1 >= 0.75: bull_c.append("Bullish Marubozu")
    if bear(c2) and bull(c1) and c1["open"] <= c2["close"] and c1["close"] >= c2["open"]: bull_c.append("Bullish Engulfing")
    if bear(c3) and b3 >= r3 * 0.45 and b2 <= r2 * 0.35 and bull(c1) and c1["close"] > (c3["open"] + c3["close"]) / 2: bull_c.append("Morning Star")
    if bull(c3) and bull(c2) and bull(c1) and c1["close"] > c2["close"] > c3["close"]: bull_c.append("Three White Soldiers")

    if uw1 >= 2.0 * b1 and lw1 <= r1 * 0.25 and bear(c1): bear_c.append("Shooting Star/Pin Bar")
    if bear(c1) and b1 / r1 >= 0.75: bear_c.append("Bearish Marubozu")
    if bull(c2) and bear(c1) and c1["open"] >= c2["close"] and c1["close"] <= c2["open"]: bear_c.append("Bearish Engulfing")
    if bull(c3) and b3 >= r3 * 0.45 and b2 <= r2 * 0.35 and bear(c1) and c1["close"] < (c3["open"] + c3["close"]) / 2: bear_c.append("Evening Star")
    if bear(c3) and bear(c2) and bear(c1) and c1["close"] < c2["close"] < c3["close"]: bear_c.append("Three Black Crows")
    return bull_c, bear_c


# ==========================================
# 5. MAIN EVALUATION ENGINE
# ==========================================
def evaluate_index(name: str, cfg: dict, state: dict):
    now = time.time()
    if state["daily_count"] >= MAX_TRADES_PER_DAY:
        return "DAILY_CAP_REACHED"
    if (now - state["cooldowns"].get(name, 0)) < COOLDOWN_MINUTES * 60:
        return "COOLDOWN"

    df_1h = fetch_candles(cfg["ticker"], "60m", "30d")
    df_15m = fetch_candles(cfg["ticker"], "15m", "10d")
    df_5m = fetch_candles(cfg["ticker"], "5m", "5d")
    if any(x is None for x in (df_1h, df_15m, df_5m)):
        return "DATA_ERROR"

    df_1h = add_indicators(df_1h)
    df_15m = add_indicators(df_15m)
    df_5m = add_indicators(df_5m)

    t1 = get_trend(df_1h)
    t15 = get_trend(df_15m)
    smc_15 = analyze_smc(df_15m)
    bull_pat, bear_pat = detect_chart_patterns(df_15m)
    bull_cd, bear_cd = detect_candlesticks(df_5m)

    l5, l15 = df_5m.iloc[-2], df_15m.iloc[-2]
    spot = float(l5["close"])
    atr_15 = float(l15["atr"])
    avg_vol = max(float(df_5m["volume"].iloc[-22:-2].mean()), 1.0)
    vol_ratio = float(l5["volume"]) / avg_vol if avg_vol > 1.0 else 1.5  # Index spot may report 0 vol

    # --- BUY (CE) SCORE ---
    buy_score, buy_reasons = 0, []
    if t1 == "BULLISH" and t15 == "BULLISH":
        buy_score += 20; buy_reasons.append("1H+15M Bullish Trend")
    if l15["ema9"] > l15["ema15"] and spot > l15["ema200"]:
        buy_score += 10; buy_reasons.append("9/15 EMA + >200 EMA")
    if smc_15["sweep_bull"] or smc_15["bos_bull"] or smc_15["fvg_bull"]:
        buy_score += 20; buy_reasons.append("SMC Sweep/BOS/FVG")
    if smc_15["in_discount"]:
        buy_score += 5; buy_reasons.append("Discount Zone")
    if smc_15["sr_buy"] or bull_pat:
        buy_score += 15; buy_reasons.append(", ".join(bull_pat) if bull_pat else "S&R Support Reject")
    if l15["rsi"] > 50 and l15["st_dir"] == 1:
        buy_score += 10; buy_reasons.append(f"RSI {l15['rsi']:.0f} + ST Green")
    if vol_ratio >= 1.3:
        buy_score += 5; buy_reasons.append(f"Vol {vol_ratio:.1f}x")
    if bull_cd:
        buy_score += 15; buy_reasons.append(", ".join(bull_cd))

    # --- SELL (PE) SCORE ---
    sell_score, sell_reasons = 0, []
    if t1 == "BEARISH" and t15 == "BEARISH":
        sell_score += 20; sell_reasons.append("1H+15M Bearish Trend")
    if l15["ema9"] < l15["ema15"] and spot < l15["ema200"]:
        sell_score += 10; sell_reasons.append("9/15 EMA + <200 EMA")
    if smc_15["sweep_bear"] or smc_15["bos_bear"] or smc_15["fvg_bear"]:
        sell_score += 20; sell_reasons.append("SMC Sweep/BOS/FVG")
    if smc_15["in_premium"]:
        sell_score += 5; sell_reasons.append("Premium Zone")
    if smc_15["sr_sell"] or bear_pat:
        sell_score += 15; sell_reasons.append(", ".join(bear_pat) if bear_pat else "S&R Resist Reject")
    if l15["rsi"] < 50 and l15["st_dir"] == -1:
        sell_score += 10; sell_reasons.append(f"RSI {l15['rsi']:.0f} + ST Red")
    if vol_ratio >= 1.3:
        sell_score += 5; sell_reasons.append(f"Vol {vol_ratio:.1f}x")
    if bear_cd:
        sell_score += 15; sell_reasons.append(", ".join(bear_cd))

    if buy_score >= MIN_CONFIDENCE_SCORE and buy_score > sell_score:
        risk = max(atr_15 * 2.0, spot * 0.0025)
        strikes_txt = build_strike_plan(spot, cfg["step"], cfg["iv"], "BUY", risk)
        msg = (
            f"🟢 *{name} — BUY CALL (CE) SIGNAL ({buy_score}/100)* 🚀\n\n"
            f"📌 *Spot Entry:* `{spot:.2f}`\n"
            f"🛑 *Spot SL:* `{spot - risk:.2f}` (-{risk:.1f} pts)\n"
            f"🎯 *Spot T1/T2/T3:* `{spot + risk*1.5:.1f}` / `{spot + risk*2.5:.1f}` / `{spot + risk*3.5:.1f}`\n\n"
            f"📊 *ATM / ITM / OTM Option Plan (Lot: {cfg['lot']}):*\n{strikes_txt}\n\n"
            f"✅ *Confluences:*\n• " + "\n• ".join(buy_reasons)
        )
        send_telegram_alert(msg)
        state["cooldowns"][name] = now
        state["daily_count"] += 1
        return f"BUY_CE_SENT ({buy_score})"

    if sell_score >= MIN_CONFIDENCE_SCORE and sell_score > buy_score:
        risk = max(atr_15 * 2.0, spot * 0.0025)
        strikes_txt = build_strike_plan(spot, cfg["step"], cfg["iv"], "SELL", risk)
        msg = (
            f"🔴 *{name} — BUY PUT (PE) SIGNAL ({sell_score}/100)* ⚠️\n\n"
            f"📌 *Spot Entry:* `{spot:.2f}`\n"
            f"🛑 *Spot SL:* `{spot + risk:.2f}` (+{risk:.1f} pts)\n"
            f"🎯 *Spot T1/T2/T3:* `{spot - risk*1.5:.1f}` / `{spot - risk*2.5:.1f}` / `{spot - risk*3.5:.1f}`\n\n"
            f"📊 *ATM / ITM / OTM Option Plan (Lot: {cfg['lot']}):*\n{strikes_txt}\n\n"
            f"✅ *Confluences:*\n• " + "\n• ".join(sell_reasons)
        )
        send_telegram_alert(msg)
        state["cooldowns"][name] = now
        state["daily_count"] += 1
        return f"BUY_PE_SENT ({sell_score})"

    return f"WAIT (CE:{buy_score} / PE:{sell_score})"


if __name__ == "__main__":
    if not is_market_open():
        print(f"[{now_ist().strftime('%Y-%m-%d %H:%M IST')}] Indian market closed. Skipping.")
    else:
        print("Running JS Options Master Bot (NIFTY & SENSEX)...")
        state = load_state()
        for idx_name, cfg in INDICES.items():
            status = evaluate_index(idx_name, cfg, state)
            print(f"{idx_name}: {status}")
            time.sleep(0.5)
        save_state(state)
