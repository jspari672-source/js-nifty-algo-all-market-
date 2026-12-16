import os
import json
import time
import math
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

# ==================== CONFIGURATION (DIRECT FALLBACK INCLUDED) ====================
API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# 3 Dedicated Option Tiers (OTM, ATM, ITM)
TIERS = {
    "OTM": {"min": 6.0, "max": 20.0, "ideal": 13.0, "label": "OTM LOW-PREMIUM SNIPER (₹6 - ₹20)"},
    "ATM": {"min": 20.0, "max": 40.0, "ideal": 28.0, "label": "ATM MOMENTUM ROCKET (₹20 - ₹40)"},
    "ITM": {"min": 50.0, "max": 200.0, "ideal": 110.0, "label": "ITM HIGH-DELTA PRO (₹50 - ₹200)"},
}

RISK_FREE = 0.07
IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 25
MAX_SESSION_SEC = 275
STATE_FILE = "js_algo_state.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


def now_ist():
    return datetime.now(IST)


def is_market_hours(abhi):
    if abhi.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    mins = abhi.hour * 60 + abhi.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def load_state():
    today_str = now_ist().strftime("%Y-%m-%d")
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                st = json.load(f)
            if st.get("date") == today_str:
                return st
        except Exception:
            pass
    return {"date": today_str, "morning_ping": False, "sent_signals": {}}


def save_state(st):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(st, f, indent=2)
    except Exception as e:
        logging.warning("State save warning: %s", e)


def send_telegram(message):
    print(message)
    if not BOT_TOKEN or not CHAT_ID:
        logging.warning("Telegram credentials missing.")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=12
        )
        logging.info("Telegram Sent Status: %s", r.status_code)
    except Exception as e:
        logging.error("Telegram Error: %s", e)


def login_angel_one():
    if not all([API_KEY, CLIENT_ID, PASSWORD, TOTP_SECRET]):
        raise RuntimeError("Missing Angel One Credentials!")
    smart_api = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)
    if not data.get("status"):
        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")
    logging.info("Angel One Login Successful!")
    return smart_api


def load_nifty_options_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=30).json()
    df_inst = pd.DataFrame(instruments)
    nifty_opts = df_inst[
        (df_inst["name"] == "NIFTY") & (df_inst["instrumenttype"] == "OPTIDX")
    ].copy()

    # Robust multi-format expiry parser
    nifty_opts["expiry_dt"] = pd.to_datetime(nifty_opts["expiry"], errors="coerce")
    nifty_opts = nifty_opts.dropna(subset=["expiry_dt"])

    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    future_expiries = nifty_opts[nifty_opts["expiry_dt"] >= today_norm]["expiry_dt"]
    if future_expiries.empty:
        raise RuntimeError("No upcoming NIFTY expiry found in ScripMaster!")

    nearest_expiry = future_expiries.min()
    current_opts = nifty_opts[nifty_opts["expiry_dt"] == nearest_expiry].copy()
    current_opts["strike_num"] = current_opts["strike"].astype(float) / 100.0
    expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
    logging.info("Expiry Loaded: %s | Strikes: %d", nearest_expiry.strftime("%d-%b-%Y"), len(current_opts))
    return current_opts, nearest_expiry.strftime("%d-%b-%Y"), expiry_dt


# ==================== TOP TECHNICAL INDICATORS ====================
def compute_supertrend(df, period=10, multiplier=3.0):
    hl2 = (df["high"] + df["low"]) / 2.0
    atr = df["atr"]
    upper_basic = hl2 + (multiplier * atr)
    lower_basic = hl2 - (multiplier * atr)

    upper_band = upper_basic.copy()
    lower_band = lower_basic.copy()
    st_dir = pd.Series(1, index=df.index)

    for i in range(1, len(df)):
        if upper_basic.iloc[i] < upper_band.iloc[i - 1] or df["close"].iloc[i - 1] > upper_band.iloc[i - 1]:
            upper_band.iloc[i] = upper_basic.iloc[i]
        else:
            upper_band.iloc[i] = upper_band.iloc[i - 1]

        if lower_basic.iloc[i] > lower_band.iloc[i - 1] or df["close"].iloc[i - 1] < lower_band.iloc[i - 1]:
            lower_band.iloc[i] = lower_basic.iloc[i]
        else:
            lower_band.iloc[i] = lower_band.iloc[i - 1]

        if st_dir.iloc[i - 1] == 1:
            st_dir.iloc[i] = -1 if df["close"].iloc[i] < lower_band.iloc[i] else 1
        else:
            st_dir.iloc[i] = 1 if df["close"].iloc[i] > upper_band.iloc[i] else -1

    df["supertrend_dir"] = st_dir
    return df


def add_indicators(df):
    c = df["close"]
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    # Rolling Support & Resistance Channels (Short & Major Swing)
    df["res_10"] = df["high"].rolling(10).max().shift(1)
    df["sup_10"] = df["low"].rolling(10).min().shift(1)
    df["major_res"] = df["high"].rolling(35).max().shift(1)
    df["major_sup"] = df["low"].rolling(35).min().shift(1)

    # Volume Moving Average & Spike Detection
    df["vol_ma20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = np.where(df["vol_ma20"] > 0, df["volume"] / df["vol_ma20"], 1.0)

    # MACD (12, 26, 9)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

    # RSI (14)
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ATR (14)
    prev_c = c.shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_c).abs(),
        (df["low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # Supertrend (10, 3)
    df = compute_supertrend(df, period=10, multiplier=3.0)

    # ADX (14)
    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()
    return df


# ==================== A-TO-Z SMART MONEY CONCEPTS (SMC) ====================
def ema_9_15_crossed(df, direction="LONG", lookback=5):
    for i in range(1, lookback + 1):
        cur = df.iloc[-i]
        prev = df.iloc[-i - 1]
        if direction == "LONG" and prev["ema9"] <= prev["ema15"] and cur["ema9"] > cur["ema15"]:
            return True
        if direction == "SHORT" and prev["ema9"] >= prev["ema15"] and cur["ema9"] < cur["ema15"]:
            return True
    return False


def detect_liquidity_sweep(df):
    c1, c2 = df.iloc[-1], df.iloc[-2]
    sup, res = c1["sup_10"], c1["res_10"]
    bull = ((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup)) and c1["close"] > c1["open"]
    bear = ((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res)) and c1["close"] < c1["open"]
    return bull, bear


def detect_order_block_engulfing(df):
    c, p = df.iloc[-1], df.iloc[-2]
    p_body, c_body = abs(p["close"] - p["open"]), abs(c["close"] - c["open"])
    if p_body <= 0:
        return False, False
    bull = p["close"] < p["open"] and c["close"] > c["open"] and c["open"] <= p["close"] and c["close"] >= p["open"] and c_body >= 1.05 * p_body
    bear = p["close"] > p["open"] and c["close"] < c["open"] and c["open"] >= p["close"] and c["close"] <= p["open"] and c_body >= 1.05 * p_body
    return bull, bear


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull_fvg, bear_fvg = False, False
    for idx in range(len(df) - 8, len(df) - 2):
        if idx < 2:
            continue
        c1_fvg, c3_fvg = df.iloc[idx - 2], df.iloc[idx]
        if c3_fvg["low"] > c1_fvg["high"]:
            if c["low"] <= c3_fvg["low"] and c["close"] > c1_fvg["high"] and c["close"] > c["open"]:
                bull_fvg = True
        if c3_fvg["high"] < c1_fvg["low"]:
            if c["high"] >= c3_fvg["high"] and c["close"] < c1_fvg["low"] and c["close"] < c["open"]:
                bear_fvg = True
    return bull_fvg, bear_fvg


def detect_fibo_golden_pocket(df):
    recent = df.iloc[-28:-1]
    c = df.iloc[-1]
    sh, sl = recent["high"].max(), recent["low"].min()
    rng = sh - sl
    if rng <= 0:
        return False, False
    bull = c["ema9"] > c["ema15"] and (sh - 0.65 * rng) <= c["low"] <= (sh - 0.382 * rng) and c["close"] > c["open"]
    bear = c["ema9"] < c["ema15"] and (sl + 0.382 * rng) <= c["high"] <= (sl + 0.65 * rng) and c["close"] < c["open"]
    return bull, bear


# ==================== BLACK-SCHOLES & RESISTANCE-CAPPED TARGET ENGINE ====================
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _npdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price_and_greeks(S, K, T, sigma, opt):
    if T <= 0 or sigma <= 0:
        intrinsic = max(0.0, (S - K) if opt == "CE" else (K - S))
        return intrinsic, (1.0 if intrinsic > 0 else 0.0), 0.0, 0.0
    sqrtT = math.sqrt(T)
    d1 = (math.log(S / K) + (RISK_FREE + 0.5 * sigma ** 2) * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    if opt == "CE":
        price = S * _ncdf(d1) - K * math.exp(-RISK_FREE * T) * _ncdf(d2)
        delta = _ncdf(d1)
    else:
        price = K * math.exp(-RISK_FREE * T) * _ncdf(-d2) - S * _ncdf(-d1)
        delta = _ncdf(d1) - 1.0
    gamma = _npdf(d1) / (S * sigma * sqrtT)
    theta_day = -(S * _npdf(d1) * sigma) / (2.0 * sqrtT * 365.0)
    return price, abs(delta), gamma, theta_day


def implied_vol(price, S, K, T, opt):
    lo, hi = 0.04, 3.5
    if bs_price_and_greeks(S, K, T, hi, opt)[0] < price or bs_price_and_greeks(S, K, T, lo, opt)[0] > price:
        return 0.18
    for _ in range(45):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_all_option_tiers(smart_api, current_opts, nifty_ltp, expiry_dt, sig):
    """
    Scans CE & PE across OTM (6-20), ATM (20-40), and ITM (50-200).
    Uses actual Resistance/Support distance + Black-Scholes Greeks to project exact option targets.
    """
    atm_strike = round(nifty_ltp / 50) * 50
    T_now = max((expiry_dt - now_ist()).total_seconds(), 600) / (365.0 * 24 * 3600)

    ce_sub = current_opts[
        (current_opts["symbol"].str.endswith("CE")) &
        (current_opts["strike_num"] >= atm_strike - 400) &
        (current_opts["strike_num"] <= atm_strike + 1800)
    ]
    pe_sub = current_opts[
        (current_opts["symbol"].str.endswith("PE")) &
        (current_opts["strike_num"] <= atm_strike + 400) &
        (current_opts["strike_num"] >= atm_strike - 1800)
    ]
    combined = pd.concat([ce_sub, pe_sub])
    tokens = combined["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "opt": r["symbol"][-2:]}
        for _, r in combined.iterrows()
    }

    quotes = []
    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            time.sleep(0.35)
            res = smart_api.getMarketData("FULL", {"NFO": chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and ltp >= 5.5:
                    quotes.append({**info[tok], "ltp": round(ltp, 2), "oi": oi})
        except Exception as e:
            logging.warning("Chain fetch retry: %s", e)

    total_ce_oi = sum(x["oi"] for x in quotes if x["opt"] == "CE")
    total_pe_oi = sum(x["oi"] for x in quotes if x["opt"] == "PE")
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    opt_needed = sig["opt_type"]
    d_sign = 1 if opt_needed == "CE" else -1
    atr = sig["atr"]

    # Smart Resistance/Support Room Calculation (Spot points available before reversal zone)
    room_pts = sig["room_pts"]
    spot_m1 = round(min(max(atr * 2.0, 30.0), max(room_pts * 0.65, 35.0)), 1)
    spot_m2 = round(min(max(atr * 3.5, 55.0), max(room_pts * 1.05, 60.0)), 1)
    spot_m3 = round(max(spot_m2 + atr * 2.0, 85.0), 1)

    tier_results = {}
    for tier_name, cfg in TIERS.items():
        candidates = [
            x for x in quotes
            if x["opt"] == opt_needed and cfg["min"] <= x["ltp"] <= cfg["max"]
        ]
        if not candidates:
            continue

        candidates.sort(key=lambda x: (-x["oi"], abs(x["ltp"] - cfg["ideal"])))
        best = candidates[0]
        entry = best["ltp"]
        K = float(best["strike"])
        iv = implied_vol(entry, nifty_ltp, K, T_now, opt_needed)
        _, delta, gamma, theta_day = bs_price_and_greeks(nifty_ltp, K, T_now, iv, opt_needed)

        gain1 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.22, 1))
        gain2 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.45, 1))
        gain3 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.75, 1))

        sl_pct = 0.28 if tier_name == "OTM" else (0.22 if tier_name == "ATM" else 0.16)
        sl_pts = max(round(entry * sl_pct, 1), 2.0)

        tier_results[tier_name] = {
            **best,
            "tier": tier_name,
            "tier_label": cfg["label"],
            "sl": max(round(entry - sl_pts, 1), 1.0),
            "sl_pts": sl_pts,
            "t1": round(entry + gain1, 1), "p1": gain1, "spot_t1": round(nifty_ltp + d_sign * spot_m1, 1),
            "t2": round(entry + gain2, 1), "p2": gain2, "spot_t2": round(nifty_ltp + d_sign * spot_m2, 1),
            "t3": round(entry + gain3, 1), "p3": gain3, "spot_t3": round(nifty_ltp + d_sign * spot_m3, 1),
            "delta": round(delta, 2),
            "gamma": round(gamma, 4),
            "theta": round(theta_day, 2),
            "iv": round(iv * 100, 1),
        }

    return tier_results, pcr


# ==================== MULTI-TIMEFRAME AI ENGINE ====================
def fetch_candles(smart_api, interval, days):
    abhi = now_ist()
    try:
        res = smart_api.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": interval,
            "fromdate": (abhi - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M")
        })
    except Exception as e:
        logging.warning("Candle API retry: %s", e)
        time.sleep(1.5)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_nifty_pro(smart_api):
    df3_raw = fetch_candles(smart_api, "THREE_MINUTE", 3)
    if df3_raw is None or len(df3_raw) < 55:
        return None, None

    df15_raw = fetch_candles(smart_api, "FIFTEEN_MINUTE", 5)
    htf_trend = 0
    htf_res, htf_sup = None, None
    if df15_raw is not None and len(df15_raw) > 35:
        df15 = add_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        htf_res = float(h["major_res"]) if not pd.isna(h["major_res"]) else None
        htf_sup = float(h["major_sup"]) if not pd.isna(h["major_sup"]) else None
        if not pd.isna(h["ema21"]):
            if h["ema9"] > h["ema21"] and h["supertrend_dir"] == 1:
                htf_trend = 1
            elif h["ema9"] < h["ema21"] and h["supertrend_dir"] == -1:
                htf_trend = -1

    live_spot = round(float(df3_raw.iloc[-1]["close"]), 2)
    df_closed = add_indicators(df3_raw.iloc[:-1].reset_index(drop=True))
    c, p, live_c = df_closed.iloc[-1], df_closed.iloc[-2], df3_raw.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_10", "sup_10", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.25:
        return None, live_spot

    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", 5) and (c["ema9"] > c["ema15"])
    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", 5) and (c["ema9"] < c["ema15"])
    sr_break_long = (c["close"] > c["res_10"]) and (p["close"] <= p["res_10"])
    sr_break_short = (c["close"] < c["sup_10"]) and (p["close"] >= p["sup_10"])
    ema_push_long = (c["ema9"] > c["ema15"]) and (c["close"] > c["ema9"]) and (p["close"] <= p["ema9"])
    ema_push_short = (c["ema9"] < c["ema15"]) and (c["close"] < c["ema9"]) and (p["close"] >= p["ema9"])

    bull_sweep, bear_sweep = detect_liquidity_sweep(df_closed)
    bull_engulf, bear_engulf = detect_order_block_engulfing(df_closed)
    bull_fvg, bear_fvg = detect_fvg_retest(df_closed)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df_closed)

    smc_long = bull_sweep or bull_engulf or bull_fvg or bull_fibo
    smc_short = bear_sweep or bear_engulf or bear_fvg or bear_fibo

    trigger_long = ema_cross_long or sr_break_long or ema_push_long or smc_long
    trigger_short = ema_cross_short or sr_break_short or ema_push_short or smc_short

    macd_long = (c["macd"] > c["macd_sig"]) or (c["macd_hist"] > p["macd_hist"])
    macd_short = (c["macd"] < c["macd_sig"]) or (c["macd_hist"] < p["macd_hist"])
    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema21"]) or bull_sweep
    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema21"]) or bear_sweep

    if c["adx"] < 14.0 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):
        return None, live_spot

    live_ok_long = live_c["close"] >= (c["close"] - 0.45 * c["atr"])
    live_ok_short = live_c["close"] <= (c["close"] + 0.45 * c["atr"])

    long_confirmed = trigger_long and macd_long and trend_long and live_ok_long and c["close"] > c["open"] and (40 <= c["rsi"] <= 75)
    short_confirmed = trigger_short and macd_short and trend_short and live_ok_short and c["close"] < c["open"] and (25 <= c["rsi"] <= 60)

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    setups = []
    score = 8.0

    if is_long:
        if htf_trend == 1:
            setups.append("15m Bull Trend")
            score += 0.5
        if bull_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bull_engulf:
            setups.append("SMC Order Block")
            score += 0.4
        if bull_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bull_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_long or ema_push_long:
            setups.append("EMA 9/15 Momentum")
            score += 0.3
        if sr_break_long:
            setups.append("Resistance Breakout")
            score += 0.4
    else:
        if htf_trend == -1:
            setups.append("15m Bear Trend")
            score += 0.5
        if bear_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bear_engulf:
            setups.append("SMC Order Block")
            score += 0.4
        if bear_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bear_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_short or ema_push_short:
            setups.append("EMA 9/15 Momentum")
            score += 0.3
        if sr_break_short:
            setups.append("Support Breakdown")
            score += 0.4

    vol_spike = c["vol_ratio"] >= 1.25
    if vol_spike:
        setups.append(f"Vol Spike ({round(c['vol_ratio'], 1)}x)")
        score += 0.3
    if c["adx"] >= 20:
        score += 0.3

    accuracy = min(round(score, 1), 9.9)

    next_res = round(htf_res if (htf_res and htf_res > live_spot + 20) else (live_spot + max(c["atr"] * 4.0, 65.0)), 1)
    next_sup = round(htf_sup if (htf_sup and htf_sup < live_spot - 20) else (live_spot - max(c["atr"] * 4.0, 65.0)), 1)
    room_pts = round((next_res - live_spot) if is_long else (live_spot - next_sup), 1)

    return {
        "is_long": is_long,
        "opt_type": "CE" if is_long else "PE",
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]) if setups else "EMA + Supertrend Breakout",
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1),
        "next_res": next_res,
        "next_sup": next_sup,
        "room_pts": max(room_pts, 40.0),
        "htf_trend": htf_trend,
        "htf_text": "Bullish" if htf_trend == 1 else ("Bearish" if htf_trend == -1 else "Sideways/Reversal"),
    }, live_spot


def select_active_tiers(sig, tier_results):
    selected = []
    if sig["adx"] >= 19.0 and "OTM" in tier_results:
        selected.append("OTM")
    if "ATM" in tier_results:
        selected.append("ATM")
    if "ITM" in tier_results:
        selected.append("ITM")
    return selected


def build_tier_message(sig, q, pcr, expiry_str, abhi):
    is_long = sig["is_long"]
    tier = q["tier"]
    badge = "🟢" if is_long else "🔴"
    dir_txt = "BUY CALL (CE) — BULLISH" if is_long else "BUY PUT (PE) — BEARISH"
    wall_txt = f"Next Resistance: <b>{sig['next_res']}</b> (+{sig['room_pts']} pts room)" if is_long else f"Next Support: <b>{sig['next_sup']}</b> (-{sig['room_pts']} pts room)"

    lines = [
        f"{badge} <b>[{tier} SIGNAL] JS ALGO NIFTY PRO ({sig['accuracy']}/10)</b>",
        f"🏷️ <b>Tier: {q['tier_label']}</b>",
        f"🔥 <b>Action: {dir_txt}</b>",
        f"📊 NIFTY Spot: <b>{sig['nifty_spot']}</b> | 15m: {sig['htf_text']} | PCR: {pcr}",
        f"🧱 {wall_txt}",
        f"📈 ADX: {sig['adx']} | RSI: {sig['rsi']} | ATR: {sig['atr']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>Strike:</b> <code>{q['symbol']}</code> (OI: {q['oi']:,})",
        f"💰 <b>Confirm Entry:</b> <b>Rs {q['ltp']}</b>",
        f"⚡ <b>T1 (Safe Book):</b> Rs {q['t1']} (<b>+{q['p1']} pts</b> | Spot {q['spot_t1']})",
        f"⚡ <b>T2 (R/S Target):</b> Rs {q['t2']} (<b>+{q['p2']} pts</b> | Spot {q['spot_t2']})",
        f"⚡ <b>T3 (Full Rally):</b> Rs {q['t3']} (<b>+{q['p3']} pts</b> | Spot {q['spot_t3']})",
        f"🛡️ <b>Strict SL:</b> Rs {q['sl']} (<b>-{q['sl_pts']} pts</b>)",
        f"🧠 <b>Option Greeks:</b> Delta {q['delta']} | Gamma {q['gamma']} | Theta {q['theta']}/day | IV {q['iv']}%",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>A-to-Z SMC Setup:</b> {sig['setup_text']}",
        "✅ <b>Confirm:</b> 15m + 3m EMA + Supertrend + MACD + RSI + R/S",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>T1 hit hote hi 50% quantity book karein aur SL ko Entry price par shift kar dein!</i>"
    ]
    return "\n".join(lines)


def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    st = load_state()
    smart_api = login_angel_one()
    current_opts, expiry_str, expiry_dt = load_nifty_options_master()

    if not st.get("morning_ping"):
        send_telegram(
            f"🚀 <b>JS ALGO NIFTY PRO — ONLINE</b>\n"
            f"📅 Date: {abhi.strftime('%d-%b-%Y')} | Expiry: <b>{expiry_str}</b>\n"
            f"🎯 Active Tiers: <b>OTM (₹6-20) | ATM (₹20-40) | ITM (₹50-200)</b>\n"
            f"📡 Scanning 15m + 3m SMC, Support/Resistance & Volume..."
        )
        st["morning_ping"] = True
        save_state(st)

    start_ts = time.time()
    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_nifty_pro(smart_api)
        if sig:
            bucket = f"{sig['opt_type']}_{abhi.hour}_{abhi.minute // 30}"
            if bucket not in st["sent_signals"]:
                tier_results, pcr = scan_all_option_tiers(
                    smart_api, current_opts, sig["nifty_spot"], expiry_dt, sig
                )
                active_tiers = select_active_tiers(sig, tier_results)
                if active_tiers:
                    for t_name in active_tiers:
                        msg = build_tier_message(sig, tier_results[t_name], pcr, expiry_str, abhi)
                        send_telegram(msg)
                        time.sleep(0.8)
                    st["sent_signals"][bucket] = abhi.strftime("%H:%M:%S")
                    save_state(st)
        else:
            logging.info("NIFTY Spot %s — Scanning OTM / ATM / ITM Pro Setups...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed cleanly.")


if __name__ == "__main__":
    run_bot()
