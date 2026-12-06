import os
import time
import logging
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

# ========================================================
# JS ALGO PRO SMC NIFTY 50 OPTIONS BOT (ZERO LATE ENTRY EDITION)
# Timeframe: 3-Min Sniper + Live Spot LTP | Pre-Cached ₹5-₹12 Strikes
# Setups: Liquidity Sweep | Engulfing OB | FVG Retest | Fibo 61.8% |
#         EMA 9/15 Cross/Bounce | SR(10) Breakout | Supertrend & EMA 50
# ========================================================

# Angel One SmartApi Credentials
API_KEY = os.getenv("ANGEL_API_KEY", "PWteqQyK").strip()
CLIENT_ID = os.getenv("ANGEL_CLIENT_ID", "J53344693").strip()
PASSWORD = os.getenv("ANGEL_PASSWORD", "50750").strip()
TOTP_SECRET = os.getenv("ANGEL_TOTP_SECRET", "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

# Telegram Credentials
BOT_TOKEN = os.getenv("TELEGRAM_TOKEN", "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()

# Low Premium Strike Range (₹5 se ₹12.5 — e.g. ₹6, ₹8, ₹10)
MIN_PREMIUM = 5.0
MAX_PREMIUM = 12.5
ANTI_HUNT_SL_POINTS = 2.5

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 20          # Har 20 second mein fast scan (zero late entry)
STRIKE_CACHE_REFRESH_SEC = 120  # Har 2 min mein ₹6/₹8/₹10 strikes pre-load rahenge
SIGNAL_COOLDOWN_MIN = 15        # Ek hi side mein 15 min tak duplicate spam nahi

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


# ========================================================
# TELEGRAM & TIME HELPERS
# ========================================================

def now_ist():
    return datetime.now(IST)


def send_telegram(message):
    print(message)
    if not BOT_TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=10
        )
    except Exception as e:
        logging.error("Telegram Error: %s", e)


# ========================================================
# ANGEL ONE LOGIN & SCRIP MASTER
# ========================================================

def login_angel_one():
    smart_api = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)
    if not data.get("status"):
        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")
    logging.info("✅ Angel One Login Successful!")
    return smart_api


def load_nifty_options_master():
    logging.info("⏳ Angel One Nifty Option Scrip Master load ho raha hai...")
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=25).json()
    df_inst = pd.DataFrame(instruments)
    nifty_opts = df_inst[
        (df_inst["name"] == "NIFTY") & (df_inst["instrumenttype"] == "OPTIDX")
    ].copy()
    nifty_opts["expiry_dt"] = pd.to_datetime(
        nifty_opts["expiry"], format="%d%b%Y", errors="coerce"
    )
    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    nearest_expiry = nifty_opts[nifty_opts["expiry_dt"] >= today_norm]["expiry_dt"].min()
    current_opts = nifty_opts[nifty_opts["expiry_dt"] == nearest_expiry].copy()
    current_opts["strike_num"] = current_opts["strike"].astype(float) / 100.0
    logging.info("✅ Nearest Expiry Loaded: %s", nearest_expiry.strftime("%d-%b-%Y"))
    return current_opts, nearest_expiry.strftime("%d-%b-%Y")


# ========================================================
# INDICATORS: EMA 9/15/50 + SR(10) + MACD + SUPERTREND + ADX
# ========================================================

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

    # EMA 9, EMA 15 & EMA 50
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    # SR Channel (10-candle Resistance & Support Breakout / Liquidity Pool)
    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)

    # MACD Momentum (12, 26, 9)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

    # RSI 14
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ATR 14
    prev_c = c.shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_c).abs(),
        (df["low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # Fixed Supertrend (10, 3)
    df = compute_supertrend(df, period=10, multiplier=3.0)

    # ADX 14
    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()

    return df


# ========================================================
# PRO SMC DETECTORS: SWEEP + ENGULFING + FVG + FIBONACCI 61.8%
# ========================================================

def ema_9_15_crossed(df, direction="LONG", lookback=4):
    for i in range(1, lookback + 1):
        cur = df.iloc[-i]
        prev = df.iloc[-i - 1]
        if direction == "LONG":
            if prev["ema9"] <= prev["ema15"] and cur["ema9"] > cur["ema15"]:
                return True
        else:
            if prev["ema9"] >= prev["ema15"] and cur["ema9"] < cur["ema15"]:
                return True
    return False


def detect_liquidity_sweep(df):
    c1 = df.iloc[-1]
    c2 = df.iloc[-2]
    sup = c1["sup_channel"]
    res = c1["res_channel"]

    bull_sweep = (
        ((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup))
        and c1["close"] > c1["open"]
    )
    bear_sweep = (
        ((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res))
        and c1["close"] < c1["open"]
    )
    return bull_sweep, bear_sweep


def detect_engulfing(df):
    c = df.iloc[-1]
    p = df.iloc[-2]
    p_body = abs(p["close"] - p["open"])
    c_body = abs(c["close"] - c["open"])
    if p_body <= 0:
        return False, False

    bull_engulf = (
        p["close"] < p["open"]
        and c["close"] > c["open"]
        and c["open"] <= p["close"]
        and c["close"] >= p["open"]
        and c_body >= (1.1 * p_body)
    )
    bear_engulf = (
        p["close"] > p["open"]
        and c["close"] < c["open"]
        and c["open"] >= p["close"]
        and c["close"] <= p["open"]
        and c_body >= (1.1 * p_body)
    )
    return bull_engulf, bear_engulf


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull_fvg = False
    bear_fvg = False

    for idx in range(len(df) - 7, len(df) - 2):
        if idx < 2:
            continue
        c1_fvg = df.iloc[idx - 2]
        c3_fvg = df.iloc[idx]

        if c3_fvg["low"] > c1_fvg["high"]:
            gap_low = c1_fvg["high"]
            gap_high = c3_fvg["low"]
            if c["low"] <= gap_high and c["close"] > gap_low and c["close"] > c["open"]:
                bull_fvg = True

        if c3_fvg["high"] < c1_fvg["low"]:
            gap_high = c1_fvg["low"]
            gap_low = c3_fvg["high"]
            if c["high"] >= gap_low and c["close"] < gap_high and c["close"] < c["open"]:
                bear_fvg = True

    return bull_fvg, bear_fvg


def detect_fibo_golden_pocket(df):
    recent = df.iloc[-25:-1]
    c = df.iloc[-1]
    swing_high = recent["high"].max()
    swing_low = recent["low"].min()
    swing_range = swing_high - swing_low
    if swing_range <= 0:
        return False, False

    fib_long_top = swing_high - (0.382 * swing_range)
    fib_long_bot = swing_high - (0.650 * swing_range)
    bull_fibo = (
        c["ema9"] > c["ema15"]
        and fib_long_bot <= c["low"] <= fib_long_top
        and c["close"] > c["open"]
        and c["close"] >= c["ema15"]
    )

    fib_short_bot = swing_low + (0.382 * swing_range)
    fib_short_top = swing_low + (0.650 * swing_range)
    bear_fibo = (
        c["ema9"] < c["ema15"]
        and fib_short_bot <= c["high"] <= fib_short_top
        and c["close"] < c["open"]
        and c["close"] <= c["ema15"]
    )

    return bull_fibo, bear_fibo


# ========================================================
# PRE-CACHED LOW PREMIUM STRIKE FINDER (ZERO DELAY)
# ========================================================

def scan_best_strike(smart_api, current_opts, nifty_ltp, opt_type):
    atm_strike = round(nifty_ltp / 50) * 50
    sub = current_opts[current_opts["symbol"].str.endswith(opt_type)].copy()
    if sub.empty:
        return None

    if opt_type == "CE":
        candidates = sub[
            (sub["strike_num"] >= atm_strike - 100) & (sub["strike_num"] <= atm_strike + 1400)
        ].sort_values("strike_num", ascending=True)
    else:
        candidates = sub[
            (sub["strike_num"] <= atm_strike + 100) & (sub["strike_num"] >= atm_strike - 1400)
        ].sort_values("strike_num", ascending=False)

    best_match = None
    best_dist_to_8 = 999.0

    for _, row in candidates.iterrows():
        sym = row["symbol"]
        tok = row["token"]
        strike_val = int(row["strike_num"])
        try:
            time.sleep(0.25)
            res = smart_api.ltpData("NFO", sym, tok)
            if not res or not res.get("status"):
                continue
            ltp = float(res["data"]["ltp"])
            if MIN_PREMIUM <= ltp <= MAX_PREMIUM:
                if strike_val == atm_strike:
                    moneyness = "ATM"
                elif (opt_type == "CE" and strike_val < atm_strike) or (opt_type == "PE" and strike_val > atm_strike):
                    moneyness = "ITM"
                else:
                    moneyness = "OTM"

                dist = abs(ltp - 8.0)
                if dist < best_dist_to_8:
                    best_dist_to_8 = dist
                    best_match = {
                        "symbol": sym,
                        "token": tok,
                        "strike": strike_val,
                        "ltp": round(ltp, 2),
                        "moneyness": moneyness
                    }
                    if 6.0 <= ltp <= 9.5:
                        break
            elif opt_type == "CE" and ltp < MIN_PREMIUM and strike_val > atm_strike:
                break
            elif opt_type == "PE" and ltp < MIN_PREMIUM and strike_val < atm_strike:
                break
        except Exception:
            continue

    return best_match


def get_instant_option_quote(smart_api, cached_strike, current_opts, nifty_ltp, opt_type):
    """
    Pehle se cached strike ka sirf 1 live LTP call karke 0.3 second mein
    exact current price nikalta hai — bilkul late entry nahi hoti!
    """
    if cached_strike:
        try:
            res = smart_api.ltpData("NFO", cached_strike["symbol"], cached_strike["token"])
            if res and res.get("status"):
                live_ltp = round(float(res["data"]["ltp"]), 2)
                if MIN_PREMIUM <= live_ltp <= (MAX_PREMIUM + 2.0):
                    cached_strike["ltp"] = live_ltp
                    return cached_strike
        except Exception:
            pass
    return scan_best_strike(smart_api, current_opts, nifty_ltp, opt_type)


# ========================================================
# 3-MINUTE EARLY SNIPER SMC ANALYZER (NO LATE ENTRY)
# ========================================================

def analyze_nifty_early_smc(smart_api):
    abhi = now_ist()
    to_date = abhi.strftime("%Y-%m-%d %H:%M")
    from_date = (abhi - timedelta(days=3)).strftime("%Y-%m-%d 09:15")

    res = smart_api.getCandleData({
        "exchange": "NSE",
        "symboltoken": "99926000",
        "interval": "THREE_MINUTE",
        "fromdate": from_date,
        "todate": to_date
    })

    if not res or not res.get("status") or not res.get("data"):
        return None

    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    if len(df) < 60:
        return None

    # Closed 3-minute candles par indicators + live candle par early trigger check
    df_closed = df.iloc[:-1].reset_index(drop=True)
    df_closed = add_indicators(df_closed)

    c = df_closed.iloc[-1]
    p = df_closed.iloc[-2]
    live_c = df.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None

    # 1. STRICT ANTI-LATE / ANTI-FOMO FILTER (Bhaag chuki candle reject hogi)
    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.32:
        return None
    if c_body > (1.8 * c["atr"]):
        return None  # Move pehle hi zyada bhaag chuka hai -> skip late entry!

    # 2. Classic Setups: EMA 9/15 Cross/Bounce & SR Channel (10) Breakout
    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", lookback=4) and (c["ema9"] > c["ema15"])
    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", lookback=4) and (c["ema9"] < c["ema15"])

    sr_break_long = (c["close"] > c["res_channel"]) and (p["close"] <= p["res_channel"])
    sr_break_short = (c["close"] < c["sup_channel"]) and (p["close"] >= p["sup_channel"])

    ema_push_long = (c["ema9"] > c["ema15"]) and (c["close"] > c["ema9"]) and (p["close"] <= p["ema9"])
    ema_push_short = (c["ema9"] < c["ema15"]) and (c["close"] < c["ema9"]) and (p["close"] >= p["ema9"])

    # 3. Pro SMC Setups: Liquidity Sweep + Engulfing + FVG Retest + Fibo 61.8%
    bull_sweep, bear_sweep = detect_liquidity_sweep(df_closed)
    bull_engulf, bear_engulf = detect_engulfing(df_closed)
    bull_fvg, bear_fvg = detect_fvg_retest(df_closed)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df_closed)

    smc_long = bull_sweep or bull_engulf or bull_fvg or bull_fibo
    smc_short = bear_sweep or bear_engulf or bear_fvg or bear_fibo

    trigger_long = ema_cross_long or sr_break_long or ema_push_long or smc_long
    trigger_short = ema_cross_short or sr_break_short or ema_push_short or smc_short

    # 4. Trend, Momentum & Live Price Continuation Check (Abhi bhi direction valid ho)
    macd_long = (c["macd"] > c["macd_sig"]) or bull_sweep or bull_engulf
    macd_short = (c["macd"] < c["macd_sig"]) or bear_sweep or bear_engulf

    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema50"]) or bull_sweep
    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema50"]) or bear_sweep

    if c["adx"] <= 16.5 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):
        return None

    # Live candle ne reverse nahi kiya hona chahiye
    live_ok_long = live_c["close"] >= (c["close"] - 0.35 * c["atr"])
    live_ok_short = live_c["close"] <= (c["close"] + 0.35 * c["atr"])

    long_confirmed = (
        trigger_long
        and macd_long
        and trend_long
        and live_ok_long
        and c["close"] > c["open"]
        and (42 <= c["rsi"] <= 72)
    )

    short_confirmed = (
        trigger_short
        and macd_short
        and trend_short
        and live_ok_short
        and c["close"] < c["open"]
        and (28 <= c["rsi"] <= 58)
    )

    if not long_confirmed and not short_confirmed:
        return None

    is_long = long_confirmed
    opt_type = "CE" if is_long else "PE"

    setups = []
    score = 8.2
    if is_long:
        if bull_sweep:
            setups.append("Liquidity Sweep")
            score += 0.6
        if bull_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.5
        if bull_fvg:
            setups.append("FVG Retest")
            score += 0.5
        if bull_fibo:
            setups.append("Fibo 61.8% Pullback")
            score += 0.5
        if ema_cross_long or ema_push_long:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_long:
            setups.append("SR(10) Breakout")
            score += 0.4
    else:
        if bear_sweep:
            setups.append("Liquidity Sweep")
            score += 0.6
        if bear_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.5
        if bear_fvg:
            setups.append("FVG Retest")
            score += 0.5
        if bear_fibo:
            setups.append("Fibo 61.8% Pullback")
            score += 0.5
        if ema_cross_short or ema_push_short:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_short:
            setups.append("SR(10) Breakout")
            score += 0.4

    if c["adx"] >= 22:
        score += 0.3
    accuracy = min(round(score, 1), 9.8)

    return {
        "direction": "BUY CALL (CE)" if is_long else "BUY PUT (PE)",
        "opt_type": opt_type,
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]),
        "nifty_spot": round(float(live_c["close"]), 2),
        "ema9": round(float(c["ema9"]), 2),
        "ema15": round(float(c["ema15"]), 2),
        "adx": round(float(c["adx"]), 1)
    }


# ========================================================
# DYNAMIC POINTS CALCULATOR (KITNE POINTS JAYEGA)
# ========================================================

def calculate_option_targets(entry_ltp, adx, accuracy):
    sl_price = max(round(entry_ltp - ANTI_HUNT_SL_POINTS, 2), 1.0)

    if adx >= 22 or accuracy >= 9.0:
        pts_1 = 4.0   # e.g. ₹6.0 -> ₹10.0 (+4 pts)
        pts_2 = 6.5   # e.g. ₹6.0 -> ₹12.5 (+6.5 pts)
        pts_3 = 9.0   # e.g. ₹6.0 -> ₹15.0 (+9 pts)
        expected_move = "+8 se +10 Points (Strong SMC Rally)"
    else:
        pts_1 = 3.0   # e.g. ₹6.0 -> ₹9.0 (+3 pts)
        pts_2 = 5.0   # e.g. ₹6.0 -> ₹11.0 (+5 pts)
        pts_3 = 7.5   # e.g. ₹6.0 -> ₹13.5 (+7.5 pts)
        expected_move = "+6 se +8 Points (Fast Scalp Move)"

    t1 = round(entry_ltp + pts_1, 2)
    t2 = round(entry_ltp + pts_2, 2)
    t3 = round(entry_ltp + pts_3, 2)

    return sl_price, t1, pts_1, t2, pts_2, t3, pts_3, expected_move


# ========================================================
# MAIN BOT LOOP (ZERO DELAY)
# ========================================================

def run_bot():
    smart_api = login_angel_one()
    current_opts, expiry_str = load_nifty_options_master()

    send_telegram(
        f"🚀 <b>JS ALGO PRO SMC (ZERO LATE ENTRY) LIVE!</b>\n"
        f"📅 Expiry: <b>{expiry_str}</b> | Strikes: <b>₹5 - ₹12.5 (Pre-Cached)</b>\n"
        f"⚡ Mode: <i>3-Min Early Sniper + SMC Sweep/OB/FVG/Fibo + EMA 9/15</i>"
    )

    cached_ce = None
    cached_pe = None
    last_cache_ts = 0.0
    last_dir = None
    last_signal_ts = 0.0

    while True:
        abhi = now_ist()

        # Market Close Check (3:25 PM IST)
        if abhi.hour > 15 or (abhi.hour == 15 and abhi.minute >= 25):
            send_telegram("🛑 <b>03:25 PM IST:</b> Market band ho gaya hai. JS Algo Pro aaj ke liye off!")
            break

        # Pre-Market Wait (9:15 AM IST se pehle)
        if abhi.hour < 9 or (abhi.hour == 9 and abhi.minute < 15):
            logging.info("⏳ Market 09:15 AM IST par khulega, wait kar rahe hain...")
            time.sleep(20)
            continue

        try:
            now_ts = time.time()
            nifty_ltp = smart_api.ltpData("NSE", "Nifty 50", "99926000")["data"]["ltp"]

            # Har 2 minute mein CE aur PE ke ₹6/₹8/₹10 strikes pehle se ready rakhna
            if (now_ts - last_cache_ts) >= STRIKE_CACHE_REFRESH_SEC or not cached_ce or not cached_pe:
                cached_ce = scan_best_strike(smart_api, current_opts, nifty_ltp, "CE")
                cached_pe = scan_best_strike(smart_api, current_opts, nifty_ltp, "PE")
                last_cache_ts = now_ts
                logging.info(
                    "⚡ Strikes Pre-Cached -> CE: %s | PE: %s",
                    cached_ce["symbol"] if cached_ce else "None",
                    cached_pe["symbol"] if cached_pe else "None"
                )

            signal = analyze_nifty_early_smc(smart_api)
            time_str = abhi.strftime("%I:%M:%S %p IST")

            if signal:
                if signal["opt_type"] == last_dir and (now_ts - last_signal_ts) < (SIGNAL_COOLDOWN_MIN * 60):
                    logging.info("⏳ %s signal cooldown mein hai...", signal["direction"])
                else:
                    target_cache = cached_ce if signal["opt_type"] == "CE" else cached_pe
                    opt_info = get_instant_option_quote(
                        smart_api, target_cache, current_opts, nifty_ltp, signal["opt_type"]
                    )

                    if opt_info:
                        entry = opt_info["ltp"]
                        sl, t1, p1, t2, p2, t3, p3, exp_move = calculate_option_targets(
                            entry, signal["adx"], signal["accuracy"]
                        )

                        emoji = "🟢" if signal["opt_type"] == "CE" else "🔴"
                        msg = (
                            f"{emoji} <b>JS ALGO PRO SMC EARLY SIGNAL</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"📌 Contract: <b>{opt_info['symbol']}</b> ({opt_info['moneyness']})\n"
                            f"⚡ Action: <b>{signal['direction']}</b>\n"
                            f"⭐ Accuracy: <b>{signal['accuracy']}/10</b>\n"
                            f"🎯 Instant Entry: <b>₹{entry:.2f}</b>\n\n"
                            f"⚡ <b>FAST TARGET 1: ₹{t1:.2f} (+{p1:.1f} Pts)</b>\n"
                            f"✅ Target 2: <b>₹{t2:.2f} (+{p2:.1f} Pts)</b>\n"
                            f"✅ Target 3: <b>₹{t3:.2f} (+{p3:.1f} Pts)</b>\n"
                            f"🛡️ Anti-Hunt SL: <b>₹{sl:.2f} (-{ANTI_HUNT_SL_POINTS:.1f} Pts)</b>\n"
                            f"🚀 Expected Move: <b>{exp_move}</b>\n\n"
                            f"📐 Setup: <i>{signal['setup_text']}</i>\n"
                            f"📊 Confirm: <i>Supertrend & EMA 50 | ADX {signal['adx']}</i>\n"
                            f"📈 Nifty Spot: <b>{nifty_ltp}</b> (EMA 9: {signal['ema9']} | 15: {signal['ema15']})\n"
                            f"⏰ Time: <b>{time_str}</b>\n"
                            f"💡 <i>Target 1 hit hote hi profit book karein ya SL cost par trail karein!</i>"
                        )
                        send_telegram(msg)
                        last_dir = signal["opt_type"]
                        last_signal_ts = now_ts
            else:
                logging.info("🔍 [%s] Nifty: %s | Early SMC setup scan...", time_str, nifty_ltp)

        except Exception as e:
            logging.error("⚠️ Loop error (retrying): %s", e)
            time.sleep(3)
            try:
                smart_api = login_angel_one()
            except Exception:
                pass

        time.sleep(SCAN_INTERVAL_SEC)


if __name__ == "__main__":
    run_bot()
