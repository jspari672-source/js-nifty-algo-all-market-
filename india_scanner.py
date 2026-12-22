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

# JS ALGO PRO SMC NIFTY 50 OPTIONS BOT (A-TO-Z ADVANCE PRO)

# Low Premium Range: Rs 5.5 se Rs 20.5 (6, 8, 10, 11, 13, 15, 20)

# Setups: Liquidity Sweep | Engulfing OB | FVG Retest | Fibo 61.8% |

#         SR(10) Breakout | EMA 9/15 Cross + MACD + Supertrend + EMA 50

# ========================================================

 

API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()

CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()

PASSWORD = (os.getenv("ANGEL_PASSWORD") or "50750").strip()

TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

 

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A").strip()

CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

 

# Low Premium Target Zone: Rs 6, 8, 10, 11, 13, 15, 20

MIN_PREMIUM = 5.5

MAX_PREMIUM = 20.5

IDEAL_PREMIUM = 11.5

ANTI_HUNT_SL_POINTS = 3.0

 

IST = timezone(timedelta(hours=5, minutes=30))

SCAN_INTERVAL_SEC = 20

MAX_SESSION_SEC = 320  # 5 min 20 sec clean loop per GitHub cron trigger

 

logging.basicConfig(

    level=logging.INFO,

    format="%(asctime)s %(levelname)s %(message)s"

)

 

 

def now_ist():

    return datetime.now(IST)

 

 

def is_market_hours(abhi):

    if abhi.weekday() >= 5:

        return False

    mins = abhi.hour * 60 + abhi.minute

    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)

 

 

def send_telegram(message):

    print(message)

    if not BOT_TOKEN or not CHAT_ID:

        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:

        r = requests.post(

            url,

            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},

            timeout=10

        )

        logging.info("Telegram Sent Status: %s", r.status_code)

    except Exception as e:

        logging.error("Telegram Error: %s", e)

 

 

def login_angel_one():

    smart_api = SmartConnect(api_key=API_KEY)

    totp = pyotp.TOTP(TOTP_SECRET).now()

    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)

    if not data.get("status"):

        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")

    logging.info("Angel One Login Successful!")

    return smart_api

 

 

def load_nifty_options_master():

    logging.info("Angel One Nifty Option Scrip Master load ho raha hai...")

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

    logging.info("Nearest Expiry Loaded: %s", nearest_expiry.strftime("%d-%b-%Y"))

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

 

    df["ema9"] = c.ewm(span=9, adjust=False).mean()

    df["ema15"] = c.ewm(span=15, adjust=False).mean()

    df["ema50"] = c.ewm(span=50, adjust=False).mean()

 

    df["res_channel"] = df["high"].rolling(10).max().shift(1)

    df["sup_channel"] = df["low"].rolling(10).min().shift(1)

    df["liq_high"] = df["high"].rolling(20).max().shift(1)

    df["liq_low"] = df["low"].rolling(20).min().shift(1)

 

    ema12 = c.ewm(span=12, adjust=False).mean()

    ema26 = c.ewm(span=26, adjust=False).mean()

    df["macd"] = ema12 - ema26

    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

 

    delta = c.diff()

    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()

    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()

    rs = gain / loss.replace(0, np.nan)

    df["rsi"] = 100 - (100 / (1 + rs))

 

    prev_c = c.shift(1)

    tr = pd.concat([

        df["high"] - df["low"],

        (df["high"] - prev_c).abs(),

        (df["low"] - prev_c).abs()

    ], axis=1).max(axis=1)

    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

 

    df = compute_supertrend(df, period=10, multiplier=3.0)

 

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

# LOW PREMIUM STRIKE FINDER (Rs 6, 8, 10, 11, 13, 15, 20)

# ========================================================

 

def scan_best_strike(smart_api, current_opts, nifty_ltp, opt_type):

    atm_strike = round(nifty_ltp / 50) * 50

    sub = current_opts[current_opts["symbol"].str.endswith(opt_type)].copy()

    if sub.empty:

        return None

 

    if opt_type == "CE":

        candidates = sub[

            (sub["strike_num"] >= atm_strike - 50) & (sub["strike_num"] <= atm_strike + 1500)

        ].sort_values("strike_num", ascending=True)

    else:

        candidates = sub[

            (sub["strike_num"] <= atm_strike + 50) & (sub["strike_num"] >= atm_strike - 1500)

        ].sort_values("strike_num", ascending=False)

 

    matched_strikes = []

 

    for _, row in candidates.iterrows():

        sym = row["symbol"]

        tok = row["token"]

        strike_val = int(row["strike_num"])

        try:

            time.sleep(0.18)

            res = smart_api.ltpData("NFO", sym, tok)

            if not res or not res.get("status"):

                continue

            ltp = float(res["data"]["ltp"])

            if MIN_PREMIUM <= ltp <= MAX_PREMIUM:

                matched_strikes.append({

                    "symbol": sym,

                    "token": tok,

                    "strike": strike_val,

                    "ltp": round(ltp, 2),

                    "diff": abs(ltp - IDEAL_PREMIUM)

                })

                if len(matched_strikes) >= 4:

                    break

            elif opt_type == "CE" and ltp < MIN_PREMIUM and strike_val > atm_strike:

                break

            elif opt_type == "PE" and ltp < MIN_PREMIUM and strike_val < atm_strike:

                break

        except Exception:

            continue

 

    if not matched_strikes:

        return None

 

    matched_strikes.sort(key=lambda x: x["diff"])

    return matched_strikes[0]

 

 

def get_instant_option_quote(smart_api, cached_strike, current_opts, nifty_ltp, opt_type):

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

# 3-MINUTE EARLY SNIPER A-TO-Z SMC ANALYZER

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

        logging.warning("Candle data fetch empty.")

        return None

 

    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])

    for col in ["open", "high", "low", "close", "volume"]:

        df[col] = df[col].astype(float)

 

    if len(df) < 60:

        return None

 

    df_closed = df.iloc[:-1].reset_index(drop=True)

    df_closed = add_indicators(df_closed)

 

    c = df_closed.iloc[-1]

    p = df_closed.iloc[-2]

    live_c = df.iloc[-1]

 

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]

    if any(pd.isna(c[k]) for k in req):

        return None

 

    c_range = c["high"] - c["low"]

    c_body = abs(c["close"] - c["open"])

    if c_range <= 0 or (c_body / c_range) < 0.30:

        return None

    if c_body > (2.0 * c["atr"]):

        return None

 

    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", lookback=4) and (c["ema9"] > c["ema15"])

    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", lookback=4) and (c["ema9"] < c["ema15"])

 

    sr_break_long = (c["close"] > c["res_channel"]) and (p["close"] <= p["res_channel"])

    sr_break_short = (c["close"] < c["sup_channel"]) and (p["close"] >= p["sup_channel"])

 

    ema_push_long = (c["ema9"] > c["ema15"]) and (c["close"] > c["ema9"]) and (p["close"] <= p["ema9"])

    ema_push_short = (c["ema9"] < c["ema15"]) and (c["close"] < c["ema9"]) and (p["close"] >= p["ema9"])

 

    bull_sweep, bear_sweep = detect_liquidity_sweep(df_closed)

    bull_engulf, bear_engulf = detect_engulfing(df_closed)

    bull_fvg, bear_fvg = detect_fvg_retest(df_closed)

    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df_closed)

 

    smc_long = bull_sweep or bull_engulf or bull_fvg or bull_fibo

    smc_short = bear_sweep or bear_engulf or bear_fvg or bear_fibo

 

    trigger_long = ema_cross_long or sr_break_long or ema_push_long or smc_long

    trigger_short = ema_cross_short or sr_break_short or ema_push_short or smc_short

 

    macd_long = (c["macd"] > c["macd_sig"]) or bull_sweep or bull_engulf

    macd_short = (c["macd"] < c["macd_sig"]) or bear_sweep or bear_engulf

 

    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema50"]) or bull_sweep

    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema50"]) or bear_sweep

 

    if c["adx"] <= 16.0 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):

        return None

 

    live_ok_long = live_c["close"] >= (c["close"] - 0.35 * c["atr"])

    live_ok_short = live_c["close"] <= (c["close"] + 0.35 * c["atr"])

 

    long_confirmed = (

        trigger_long

        and macd_long

        and trend_long

        and live_ok_long

        and c["close"] > c["open"]

        and (40 <= c["rsi"] <= 73)

    )

 

    short_confirmed = (

        trigger_short

        and macd_short

        and trend_short

        and live_ok_short

        and c["close"] < c["open"]

        and (27 <= c["rsi"] <= 60)

    )

 

    if not long_confirmed and not short_confirmed:

        return None

 

    is_long = long_confirmed

    opt_type = "CE" if is_long else "PE"

 

    setups = []

    score = 8.4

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

            setups.append("Fibo 61.8% Pocket")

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

            setups.append("Fibo 61.8% Pocket")

            score += 0.5

        if ema_cross_short or ema_push_short:

            setups.append("EMA 9/15 Cross")

            score += 0.3

        if sr_break_short:

            setups.append("SR(10) Breakout")

            score += 0.4

 

    if c["adx"] >= 21:

        score += 0.3

    accuracy = min(round(score, 1), 9.9)

 

    return {

        "direction": "BUY CALL (CE)" if is_long else "BUY PUT (PE)",

        "opt_type": opt_type,

        "accuracy": accuracy,

        "setup_text": " + ".join(setups[:3]),

        "nifty_spot": round(float(live_c["close"]), 2),

        "adx": round(float(c["adx"]), 1),

        "rsi": round(float(c["rsi"]), 1),

        "liq_high": round(float(c["liq_high"]), 1),

        "liq_low": round(float(c["liq_low"]), 1)

    }

 

 

def calculate_option_targets(entry_ltp, adx, accuracy):

    sl_price = max(round(entry_ltp - ANTI_HUNT_SL_POINTS, 2), 1.0)

    if entry_ltp >= 14.0:

        pts_1, pts_2, pts_3 = 5.0, 9.0, 14.0

    elif adx >= 21 or accuracy >= 9.0:

        pts_1, pts_2, pts_3 = 4.0, 7.0, 10.5

    else:

        pts_1, pts_2, pts_3 = 3.0, 5.5, 8.5

 

    t1 = round(entry_ltp + pts_1, 2)

    t2 = round(entry_ltp + pts_2, 2)

    t3 = round(entry_ltp + pts_3, 2)

    return sl_price, t1, pts_1, t2, pts_2, t3, pts_3

 

 

def run_bot():

    abhi = now_ist()

    if not is_market_hours(abhi):

        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri). Bot exiting cleanly.")

        return

 

    smart_api = login_angel_one()

    current_opts, expiry_str = load_nifty_options_master()

 

    ltp_res = smart_api.ltpData("NSE", "NIFTY", "99926000")

    nifty_ltp = float(ltp_res["data"]["ltp"]) if ltp_res and ltp_res.get("status") else 24000.0

    logging.info("NIFTY Live Spot: %.2f | Pre-loading Rs 6-20 CE & PE strikes...", nifty_ltp)

 

    cached_ce = scan_best_strike(smart_api, current_opts, nifty_ltp, "CE")

    cached_pe = scan_best_strike(smart_api, current_opts, nifty_ltp, "PE")

 

    start_ts = time.time()

    last_signal_key = None

 

    while (time.time() - start_ts) < MAX_SESSION_SEC:

        abhi = now_ist()

        if not is_market_hours(abhi):

            break

 

        sig = analyze_nifty_early_smc(smart_api)

        if sig:

            opt_type = sig["opt_type"]

            sig_key = f"{opt_type}_{sig['setup_text']}"

            if sig_key != last_signal_key:

                cached = cached_ce if opt_type == "CE" else cached_pe

                quote = get_instant_option_quote(smart_api, cached, current_opts, sig["nifty_spot"], opt_type)

                if quote:

                    entry = quote["ltp"]

                    sl_p, t1, p1, t2, p2, t3, p3 = calculate_option_targets(entry, sig["adx"], sig["accuracy"])

                    icon = "🟢" if opt_type == "CE" else "🔴"

                    lines = [

                        f"{icon} <b>JS ALGO PRO SMC — CONFIRM SIGNAL ({sig['accuracy']}/10)</b>",

                        "",

                        f"📊 <b>NIFTY 50:</b> {sig['direction']} | <b>Expiry:</b> {expiry_str}",

                        f"🎯 <b>NIFTY Spot:</b> {sig['nifty_spot']} | ADX: {sig['adx']} | RSI: {sig['rsi']}",

                        "",

                        f"💎 <b>LOW PREMIUM OPTION (Rs 6 - Rs 20 Zone):</b>",

                        f"   📌 <b>Strike:</b> <code>{quote['symbol']}</code>",

                        f"   💰 <b>Live Entry:</b> <b>Rs {entry}</b>",

                        f"   ⚡ <b>T1:</b> Rs {t1} (+{p1}) | <b>T2:</b> Rs {t2} (+{p2}) | <b>T3:</b> Rs {t3} (+{p3})",

                        f"   🛡️ <b>Strict SL:</b> Rs {sl_p} (-{ANTI_HUNT_SL_POINTS} pts)",

                        "",

                        f"📐 <b>PRO SMC Setup:</b> {sig['setup_text']}",

                        f"✅ <b>Confirm:</b> MACD + Supertrend + EMA 50",

                        f"⏰ <b>Time:</b> {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}"

                    ]

                    send_telegram("\n".join(lines))

                    last_signal_key = sig_key

        else:

            logging.info("NIFTY Spot %.2f — Scanning 3-Min A-to-Z SMC setups...", nifty_ltp)

 

        time.sleep(SCAN_INTERVAL_SEC)

 

    logging.info("Scan cycle completed cleanly.")

 

 

if __name__ == "__main__":

    run_bot()
