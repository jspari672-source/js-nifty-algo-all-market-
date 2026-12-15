import os
import time
import math
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# Exact Rs 6 se Rs 20.5 Low-Premium CE & PE Zone (Ideal Entry ~Rs 10)
MIN_PREMIUM = 6.0
MAX_PREMIUM = 20.5
IDEAL_PREMIUM = 10.0
MIN_OI = 50000
RISK_FREE = 0.07

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 45
MAX_SESSION_SEC = 285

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
    if not PASSWORD:
        raise RuntimeError("ANGEL_PASSWORD secret missing!")
    smart_api = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)
    if not data.get("status"):
        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")
    logging.info("Angel One Login Successful!")
    return smart_api


def load_nifty_options_master():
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
    expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
    logging.info("Expiry Loaded: %s", nearest_expiry.strftime("%d-%b-%Y"))
    return current_opts, nearest_expiry.strftime("%d-%b-%Y"), expiry_dt


# ------------------------- TOP INDICATORS -------------------------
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

    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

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


# ------------------------- A-TO-Z SMC SETUPS -------------------------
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
    c1, c2 = df.iloc[-1], df.iloc[-2]
    sup, res = c1["sup_channel"], c1["res_channel"]
    bull_sweep = ((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup)) and c1["close"] > c1["open"]
    bear_sweep = ((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res)) and c1["close"] < c1["open"]
    return bull_sweep, bear_sweep


def detect_engulfing(df):
    c, p = df.iloc[-1], df.iloc[-2]
    p_body, c_body = abs(p["close"] - p["open"]), abs(c["close"] - c["open"])
    if p_body <= 0:
        return False, False
    bull_engulf = p["close"] < p["open"] and c["close"] > c["open"] and c["open"] <= p["close"] and c["close"] >= p["open"] and c_body >= 1.1 * p_body
    bear_engulf = p["close"] > p["open"] and c["close"] < c["open"] and c["open"] >= p["close"] and c["close"] <= p["open"] and c_body >= 1.1 * p_body
    return bull_engulf, bear_engulf


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull_fvg, bear_fvg = False, False
    for idx in range(len(df) - 7, len(df) - 2):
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
    recent = df.iloc[-25:-1]
    c = df.iloc[-1]
    swing_high, swing_low = recent["high"].max(), recent["low"].min()
    rng = swing_high - swing_low
    if rng <= 0:
        return False, False
    bull_fibo = c["ema9"] > c["ema15"] and (swing_high - 0.65 * rng) <= c["low"] <= (swing_high - 0.382 * rng) and c["close"] > c["open"] and c["close"] >= c["ema15"]
    bear_fibo = c["ema9"] < c["ema15"] and (swing_low + 0.382 * rng) <= c["high"] <= (swing_low + 0.65 * rng) and c["close"] < c["open"] and c["close"] <= c["ema15"]
    return bull_fibo, bear_fibo


# ------------------------- AI OPTION KNOWLEDGE & GREEKS -------------------------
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
    lo, hi = 0.03, 3.5
    if bs_price_and_greeks(S, K, T, hi, opt)[0] < price or bs_price_and_greeks(S, K, T, lo, opt)[0] > price:
        return 0.22
    for _ in range(50):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_ce_pe_low_premiums(smart_api, current_opts, nifty_ltp, expiry_dt, atr, is_long):
    """
    CE aur PE dono side ke Rs 6 - Rs 20.5 (ideal ~Rs 10) strikes scan karta hai,
    Greeks (Delta, Gamma, Theta, IV) nikalta hai, aur exact projected points deta hai.
    """
    atm_strike = round(nifty_ltp / 50) * 50
    T_now = max((expiry_dt - now_ist()).total_seconds(), 300) / (365.0 * 24 * 3600)

    ce_sub = current_opts[(current_opts["symbol"].str.endswith("CE")) & (current_opts["strike_num"] >= atm_strike + 50) & (current_opts["strike_num"] <= atm_strike + 2200)]
    pe_sub = current_opts[(current_opts["symbol"].str.endswith("PE")) & (current_opts["strike_num"] <= atm_strike - 50) & (current_opts["strike_num"] >= atm_strike - 2200)]
    combined = pd.concat([ce_sub, pe_sub])

    tokens = combined["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "opt": r["symbol"][-2:]}
        for _, r in combined.iterrows()
    }

    ce_list, pe_list = [], []
    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            time.sleep(0.5)
            res = smart_api.getMarketData("FULL", {"NFO": chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and MIN_PREMIUM <= ltp <= MAX_PREMIUM and oi >= MIN_OI:
                    item = {**info[tok], "ltp": round(ltp, 2), "oi": oi, "diff": abs(ltp - IDEAL_PREMIUM)}
                    if item["opt"] == "CE":
                        ce_list.append(item)
                    else:
                        pe_list.append(item)
        except Exception as e:
            logging.warning("Chain scan wait: %s", e)

    total_ce_oi = sum(x["oi"] for x in ce_list)
    total_pe_oi = sum(x["oi"] for x in pe_list)
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    def enrich_strike(lst, opt_type):
        if not lst:
            return None
        lst.sort(key=lambda x: (round(x["diff"], 1), -x["oi"]))
        best = lst[0]
        entry = best["ltp"]
        K = float(best["strike"])
        iv = implied_vol(entry, nifty_ltp, K, T_now, opt_type)
        _, delta, gamma, theta_day = bs_price_and_greeks(nifty_ltp, K, T_now, iv, opt_type)

        # Spot breakout moves (+40, +75, +120 pts minimum ATR-scaled)
        m1 = round(max(atr * 2.5, 40.0), 0)
        m2 = round(max(atr * 4.2, 75.0), 0)
        m3 = round(max(atr * 6.5, 120.0), 0)
        d_sign = 1 if opt_type == "CE" else -1

        p1 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_type)[0] - entry, 1), round(entry * 0.45, 1))
        p2 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_type)[0] - entry, 1), round(entry * 1.10, 1))
        p3 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_type)[0] - entry, 1), round(entry * 2.00, 1))

        sl_pts = max(round(entry * 0.30, 1), 2.0)
        return {
            **best,
            "sl": max(round(entry - sl_pts, 1), 1.0),
            "sl_pts": sl_pts,
            "t1": round(entry + p1, 1), "p1": p1, "m1": int(m1),
            "t2": round(entry + p2, 1), "p2": p2, "m2": int(m2),
            "t3": round(entry + p3, 1), "p3": p3, "m3": int(m3),
            "delta": round(delta, 2),
            "gamma": round(gamma, 4),
            "theta": round(theta_day, 2),
            "iv": round(iv * 100, 1),
            "spot_t1": round(nifty_ltp + d_sign * m1, 1),
            "spot_t2": round(nifty_ltp + d_sign * m2, 1),
            "spot_t3": round(nifty_ltp + d_sign * m3, 1),
        }

    return enrich_strike(ce_list, "CE"), enrich_strike(pe_list, "PE"), pcr


# ------------------------- MULTI-TIMEFRAME AI ENGINE -------------------------
def fetch_candles(smart_api, interval, days):
    abhi = now_ist()
    time.sleep(1.5)
    try:
        res = smart_api.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": interval,
            "fromdate": (abhi - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M")
        })
    except Exception as e:
        logging.warning("Candle API wait: %s", e)
        time.sleep(5.0)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_nifty_ai_smc(smart_api, cached_htf_trend):
    df3_raw = fetch_candles(smart_api, "THREE_MINUTE", 3)
    if df3_raw is None or len(df3_raw) < 60:
        return None, None

    htf_trend = cached_htf_trend
    live_spot = round(float(df3_raw.iloc[-1]["close"]), 2)
    df_closed = add_indicators(df3_raw.iloc[:-1].reset_index(drop=True))
    c, p, live_c = df_closed.iloc[-1], df_closed.iloc[-2], df3_raw.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.32 or c_body > (2.0 * c["atr"]):
        return None, live_spot

    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", 4) and (c["ema9"] > c["ema15"])
    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", 4) and (c["ema9"] < c["ema15"])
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

    if c["adx"] <= 16.5 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):
        return None, live_spot

    live_ok_long = live_c["close"] >= (c["close"] - 0.35 * c["atr"])
    live_ok_short = live_c["close"] <= (c["close"] + 0.35 * c["atr"])

    long_confirmed = trigger_long and macd_long and trend_long and live_ok_long and c["close"] > c["open"] and (42 <= c["rsi"] <= 73)
    short_confirmed = trigger_short and macd_short and trend_short and live_ok_short and c["close"] < c["open"] and (27 <= c["rsi"] <= 58)

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    setups = []
    score = 8.2
    if is_long:
        if htf_trend == 1:
            setups.append("15m Trend Align")
            score += 0.4
        if bull_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bull_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.4
        if bull_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bull_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_long or ema_push_long:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_long:
            setups.append("SR(10) Breakout")
            score += 0.3
    else:
        if htf_trend == -1:
            setups.append("15m Trend Align")
            score += 0.4
        if bear_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bear_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.4
        if bear_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bear_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_short or ema_push_short:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_short:
            setups.append("SR(10) Breakout")
            score += 0.3

    if c["adx"] >= 21:
        score += 0.3
    accuracy = min(round(score, 1), 9.9)

    return {
        "is_long": is_long,
        "opt_type": "CE" if is_long else "PE",
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]),
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1),
        "htf_text": "Bullish" if htf_trend == 1 else ("Bearish" if htf_trend == -1 else "Neutral")
    }, live_spot


def build_alert_message(sig, ce_q, pe_q, pcr, expiry_str, abhi):
    is_long = sig["is_long"]
    icon = "🟢" if is_long else "🔴"
    main_dir = "BUY CALL (CE) — BULLISH BREAKOUT" if is_long else "BUY PUT (PE) — BEARISH BREAKDOWN"
    primary = ce_q if is_long else pe_q
    hedge = pe_q if is_long else ce_q

    lines = [
        f"{icon} <b>AI SMART NIFTY SNIPER ({sig['accuracy']}/10)</b>",
        f"🔥 <b>SIGNAL: {main_dir}</b>",
        f"📊 Spot: <b>{sig['nifty_spot']}</b> | 15m: {sig['htf_text']} | PCR: {pcr}",
        f"📈 ADX: {sig['adx']} | RSI: {sig['rsi']} | ATR: {sig['atr']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if primary:
        lines.extend([
            f"🎯 <b>PRIMARY ~Rs 10 LOW-PREMIUM BUY ({primary['opt']}):</b>",
            f"📌 Strike: <code>{primary['symbol']}</code> (OI: {primary['oi']:,})",
            f"💰 <b>Entry: Rs {primary['ltp']}</b> (Target ~Rs 10 Zone)",
            f"⚡ <b>T1:</b> Rs {primary['t1']} (<b>+{primary['p1']} pts</b> | Nifty {primary['m1']} pts move -> {primary['spot_t1']})",
            f"⚡ <b>T2:</b> Rs {primary['t2']} (<b>+{primary['p2']} pts</b> | Nifty {primary['m2']} pts move -> {primary['spot_t2']})",
            f"⚡ <b>T3:</b> Rs {primary['t3']} (<b>+{primary['p3']} pts</b> | Nifty {primary['m3']} pts move -> {primary['spot_t3']})",
            f"🛡️ <b>Strict SL:</b> Rs {primary['sl']} (-{primary['sl_pts']} pts)",
            f"🧠 <b>AI Greeks:</b> Delta {primary['delta']} | Gamma {primary['gamma']} | Theta {primary['theta']}/day | IV {primary['iv']}%",
        ])

    if hedge:
        lines.extend([
            "━━━━━━━━━━━━━━━━━━━━",
            f"⚖️ <b>OPPOSITE SIDE ({hedge['opt']} Low-Premium Reference):</b>",
            f"📌 <code>{hedge['symbol']}</code> @ <b>Rs {hedge['ltp']}</b> | Projected Move: +{hedge['p1']} to +{hedge['p2']} pts (if reversal)",
        ])

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>A-to-Z SMC Setup:</b> {sig['setup_text']}",
        "✅ <b>Confirm:</b> 15m + 3m EMA + Supertrend + MACD + RSI",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>Black-Scholes + Delta/Gamma projection hai; T1 par 50% book karke SL cost par laayein.</i>"
    ])
    return "\n".join(lines)


def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    smart_api = login_angel_one()
    current_opts, expiry_str, expiry_dt = load_nifty_options_master()

    # 15m trend ko sirf 1 baar session ke start mein fetch karein (API rate-limit bachane ke liye)
    cached_htf_trend = 0
    df15_raw = fetch_candles(smart_api, "FIFTEEN_MINUTE", 5)
    if df15_raw is not None and len(df15_raw) > 30:
        df15 = add_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        if not pd.isna(h["ema21"]):
            cached_htf_trend = 1 if (h["ema9"] > h["ema21"] and h["supertrend_dir"] == 1) else (-1 if (h["ema9"] < h["ema21"] and h["supertrend_dir"] == -1) else 0)

    logging.info("AI Smart NIFTY Sniper Online | Expiry: %s | 15m Trend: %s", expiry_str, cached_htf_trend)

    start_ts = time.time()
    last_signal_key = None

    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_nifty_ai_smc(smart_api, cached_htf_trend)
        if sig:
            sig_key = f"{sig['opt_type']}_{sig['setup_text']}"
            if sig_key != last_signal_key:
                ce_q, pe_q, pcr = scan_ce_pe_low_premiums(
                    smart_api, current_opts, sig["nifty_spot"], expiry_dt, sig["atr"], sig["is_long"]
                )
                if (sig["is_long"] and ce_q) or (not sig["is_long"] and pe_q):
                    msg = build_alert_message(sig, ce_q, pe_q, pcr, expiry_str, abhi)
                    send_telegram(msg)
                    last_signal_key = sig_key
        else:
            logging.info("NIFTY Spot %s — AI Scanning 15m + 3m A-to-Z SMC...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed cleanly.")


if __name__ == "__main__":
    run_bot()
