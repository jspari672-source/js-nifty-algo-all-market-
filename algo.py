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

# ==================== CONFIGURATION ====================
API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# Moneyness-based strike selection (NO premium/price limit — pure live price)
TIERS = {
    "ATM": {"offset": 0,   "sl_pct": 0.20},   # Exact ATM strike
    "OTM": {"offset": 100, "sl_pct": 0.25},   # 2 strikes OTM (high liquidity)
    "ITM": {"offset": 100, "sl_pct": 0.15},   # 2 strikes ITM (high delta)
}

MIN_CONFLUENCE_VOTES = 7   # Out of 12 total indicator confirmations
RISK_FREE = 0.07
IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 25
MAX_SESSION_SEC = 275
STATE_FILE = "js_algo_state.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def now_ist():
    return datetime.now(IST)


def is_market_hours(abhi):
    if abhi.weekday() >= 5:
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
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=12
        )
        logging.info("Telegram Status: %s", r.status_code)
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
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=30).json()
    df_inst = pd.DataFrame(instruments)
    nifty_opts = df_inst[(df_inst["name"] == "NIFTY") & (df_inst["instrumenttype"] == "OPTIDX")].copy()
    nifty_opts["expiry_dt"] = pd.to_datetime(nifty_opts["expiry"], errors="coerce")
    nifty_opts = nifty_opts.dropna(subset=["expiry_dt"])

    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    future_expiries = nifty_opts[nifty_opts["expiry_dt"] >= today_norm]["expiry_dt"]
    if future_expiries.empty:
        raise RuntimeError("No upcoming NIFTY expiry found!")

    nearest_expiry = future_expiries.min()
    current_opts = nifty_opts[nifty_opts["expiry_dt"] == nearest_expiry].copy()
    current_opts["strike_num"] = current_opts["strike"].astype(float) / 100.0
    expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
    return current_opts, nearest_expiry.strftime("%d-%b-%Y"), expiry_dt


# ==================== ALL-IN-ONE BUY/SELL INDICATORS ====================
def hull_ma(series, period):
    half = max(int(period / 2), 1)
    sqrt_p = max(int(math.sqrt(period)), 1)
    w_half = series.rolling(half).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(), raw=True
    )
    w_full = series.rolling(period).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(), raw=True
    )
    return (2 * w_half - w_full).rolling(sqrt_p).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(), raw=True
    )


def compute_supertrend(df, period=10, multiplier=3.0):
    hl2 = (df["high"] + df["low"]) / 2.0
    atr = df["atr"]
    ub = hl2 + (multiplier * atr)
    lb = hl2 - (multiplier * atr)
    upper_band, lower_band = ub.copy(), lb.copy()
    st_dir = pd.Series(1, index=df.index)

    for i in range(1, len(df)):
        upper_band.iloc[i] = ub.iloc[i] if (ub.iloc[i] < upper_band.iloc[i - 1] or df["close"].iloc[i - 1] > upper_band.iloc[i - 1]) else upper_band.iloc[i - 1]
        lower_band.iloc[i] = lb.iloc[i] if (lb.iloc[i] > lower_band.iloc[i - 1] or df["close"].iloc[i - 1] < lower_band.iloc[i - 1]) else lower_band.iloc[i - 1]
        if st_dir.iloc[i - 1] == 1:
            st_dir.iloc[i] = -1 if df["close"].iloc[i] < lower_band.iloc[i] else 1
        else:
            st_dir.iloc[i] = 1 if df["close"].iloc[i] > upper_band.iloc[i] else -1

    df["supertrend_dir"] = st_dir
    return df


def add_all_indicators(df):
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    prev_c = c.shift(1)

    # 1. EMAs (9, 15, 21, 50) + Hull MA (20)
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    df["hma20"] = hull_ma(c, 20)

    # 2. ATR (14) & Supertrend (10, 3)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df = compute_supertrend(df, 10, 3.0)

    # 3. Ichimoku Tenkan (9) / Kijun (26)
    df["tenkan"] = (h.rolling(9).max() + l.rolling(9).min()) / 2.0
    df["kijun"] = (h.rolling(26).max() + l.rolling(26).min()) / 2.0

    # 4. MACD (12, 26, 9)
    df["macd"] = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

    # 5. RSI (14) & StochRSI
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
    s_min, s_max = df["rsi"].rolling(14).min(), df["rsi"].rolling(14).max()
    df["stoch_k"] = (100 * (df["rsi"] - s_min) / (s_max - s_min).replace(0, np.nan)).rolling(3).mean()

    # 6. CCI (20)
    tp = (h + l + c) / 3.0
    tp_sma = tp.rolling(20).mean()
    mad = (tp - tp_sma).abs().rolling(20).mean().replace(0, np.nan)
    df["cci"] = (tp - tp_sma) / (0.015 * mad)

    # 7. ADX (14)
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()

    # 8. Bollinger Bands + Keltner Squeeze
    bb_mid, bb_std = c.rolling(20).mean(), c.rolling(20).std()
    df["bb_upper"], df["bb_lower"] = bb_mid + 2.0 * bb_std, bb_mid - 2.0 * bb_std
    kc_mid = c.ewm(span=20, adjust=False).mean()
    df["kc_upper"], df["kc_lower"] = kc_mid + 1.5 * df["atr"], kc_mid - 1.5 * df["atr"]

    # 9. Support/Resistance + Volume Spike
    df["res_10"] = h.rolling(10).max().shift(1)
    df["sup_10"] = l.rolling(10).min().shift(1)
    df["major_res"] = h.rolling(35).max().shift(1)
    df["major_sup"] = l.rolling(35).min().shift(1)
    vol_ma = v.rolling(20).mean().replace(0, np.nan)
    df["vol_ratio"] = (v / vol_ma).fillna(1.0)
    return df


# ==================== BLACK-SCHOLES & LIVE ATM / OTM / ITM SCANNER ====================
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
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_live_option_tiers(smart_api, current_opts, nifty_ltp, expiry_dt, sig):
    atm_strike = round(nifty_ltp / 50) * 50
    T_now = max((expiry_dt - now_ist()).total_seconds(), 600) / (365.0 * 24 * 3600)

    opt_needed = sig["opt_type"]
    d_sign = 1 if opt_needed == "CE" else -1

    # Pure moneyness strikes (no price limit)
    target_strikes = {
        "ATM": atm_strike,
        "OTM": atm_strike + (d_sign * TIERS["OTM"]["offset"]),
        "ITM": atm_strike - (d_sign * TIERS["ITM"]["offset"]),
    }

    ce_sub = current_opts[
        (current_opts["symbol"].str.endswith("CE")) &
        (current_opts["strike_num"] >= atm_strike - 400) &
        (current_opts["strike_num"] <= atm_strike + 400)
    ]
    pe_sub = current_opts[
        (current_opts["symbol"].str.endswith("PE")) &
        (current_opts["strike_num"] >= atm_strike - 400) &
        (current_opts["strike_num"] <= atm_strike + 400)
    ]
    combined = pd.concat([ce_sub, pe_sub])
    tokens = combined["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "opt": r["symbol"][-2:]}
        for _, r in combined.iterrows()
    }

    quotes = []
    for i in range(0, len(tokens), 50):
        try:
            time.sleep(0.3)
            res = smart_api.getMarketData("FULL", {"NFO": tokens[i:i + 50]})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and ltp > 0:
                    quotes.append({**info[tok], "ltp": round(ltp, 2), "oi": oi})
        except Exception as e:
            logging.warning("Option chain retry: %s", e)

    ce_oi = sum(x["oi"] for x in quotes if x["opt"] == "CE")
    pe_oi = sum(x["oi"] for x in quotes if x["opt"] == "PE")
    pcr = round(pe_oi / ce_oi, 2) if ce_oi > 0 else 1.0

    atr = sig["atr"]
    room_pts = sig["room_pts"]
    spot_m1 = round(min(max(atr * 1.9, 30.0), max(room_pts * 0.65, 35.0)), 1)
    spot_m2 = round(min(max(atr * 3.3, 55.0), max(room_pts * 1.00, 60.0)), 1)
    spot_m3 = round(max(spot_m2 + atr * 2.0, 85.0), 1)

    tier_results = {}
    for tier_name in ["ATM", "OTM", "ITM"]:
        cfg = TIERS[tier_name]
        desired_k = target_strikes[tier_name]
        cands = [x for x in quotes if x["opt"] == opt_needed and x["strike"] == desired_k]
        if not cands:
            cands = sorted(
                [x for x in quotes if x["opt"] == opt_needed],
                key=lambda x: (abs(x["strike"] - desired_k), -x["oi"])
            )
        if not cands:
            continue

        best = cands[0]
        entry = best["ltp"]
        K = float(best["strike"])
        iv = implied_vol(entry, nifty_ltp, K, T_now, opt_needed)
        _, delta, gamma, theta_day = bs_price_and_greeks(nifty_ltp, K, T_now, iv, opt_needed)

        g1 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.15, 1))
        g2 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.30, 1))
        g3 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.50, 1))
        sl_pts = max(round(entry * cfg["sl_pct"], 1), 2.0)

        tier_results[tier_name] = {
            **best,
            "sl": max(round(entry - sl_pts, 1), 1.0),
            "sl_pts": sl_pts,
            "t1": round(entry + g1, 1),
            "t2": round(entry + g2, 1),
            "t3": round(entry + g3, 1),
            "delta": round(delta, 2),
            "theta": round(theta_day, 2),
        }

    return tier_results, pcr, (
        round(nifty_ltp + d_sign * spot_m1, 1),
        round(nifty_ltp + d_sign * spot_m2, 1),
        round(nifty_ltp + d_sign * spot_m3, 1),
    )


# ==================== ALL-INDICATOR CONFLUENCE VOTING ENGINE ====================
def fetch_candles(smart_api, interval, days):
    abhi = now_ist()
    try:
        res = smart_api.getCandleData({
            "exchange": "NSE", "symboltoken": "99926000", "interval": interval,
            "fromdate": (abhi - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M")
        })
    except Exception as e:
        logging.warning("Candle API retry: %s", e)
        time.sleep(1.2)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_all_indicators(smart_api):
    df3_raw = fetch_candles(smart_api, "THREE_MINUTE", 3)
    if df3_raw is None or len(df3_raw) < 55:
        return None, None

    df15_raw = fetch_candles(smart_api, "FIFTEEN_MINUTE", 5)
    htf_trend, htf_res, htf_sup = 0, None, None
    if df15_raw is not None and len(df15_raw) > 35:
        df15 = add_all_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        htf_res = float(h["major_res"]) if not pd.isna(h["major_res"]) else None
        htf_sup = float(h["major_sup"]) if not pd.isna(h["major_sup"]) else None
        if not pd.isna(h["ema21"]):
            if h["ema9"] > h["ema21"] and h["supertrend_dir"] == 1:
                htf_trend = 1
            elif h["ema9"] < h["ema21"] and h["supertrend_dir"] == -1:
                htf_trend = -1

    live_spot = round(float(df3_raw.iloc[-1]["close"]), 2)
    df = add_all_indicators(df3_raw.iloc[:-1].reset_index(drop=True))
    c, p = df.iloc[-1], df.iloc[-2]

    req = ["ema9", "ema15", "ema21", "hma20", "supertrend_dir", "tenkan", "kijun", "macd", "macd_sig", "rsi", "stoch_k", "cci", "adx", "atr"]
    if any(pd.isna(c[k]) for k in req) or c["adx"] < 15.0:
        return None, live_spot

    bull_votes, bear_votes = [], []

    # 1. EMA 9/15/21 Alignment
    if c["ema9"] > c["ema15"] and c["close"] > c["ema21"]:
        bull_votes.append("EMA 9/15/21")
    elif c["ema9"] < c["ema15"] and c["close"] < c["ema21"]:
        bear_votes.append("EMA 9/15/21")

    # 2. Hull MA (20) Trend
    if c["close"] > c["hma20"]:
        bull_votes.append("HMA 20")
    else:
        bear_votes.append("HMA 20")

    # 3. Supertrend (10, 3)
    if c["supertrend_dir"] == 1:
        bull_votes.append("Supertrend")
    else:
        bear_votes.append("Supertrend")

    # 4. Ichimoku Tenkan/Kijun
    if c["tenkan"] > c["kijun"]:
        bull_votes.append("Ichimoku")
    elif c["tenkan"] < c["kijun"]:
        bear_votes.append("Ichimoku")

    # 5. MACD Momentum
    if c["macd"] > c["macd_sig"] and c["macd_hist"] >= p["macd_hist"]:
        bull_votes.append("MACD")
    elif c["macd"] < c["macd_sig"] and c["macd_hist"] <= p["macd_hist"]:
        bear_votes.append("MACD")

    # 6. RSI (14) Zone
    if 46 <= c["rsi"] <= 74:
        bull_votes.append("RSI")
    elif 26 <= c["rsi"] <= 54:
        bear_votes.append("RSI")

    # 7. StochRSI
    if c["stoch_k"] > 50 and c["stoch_k"] > p["stoch_k"]:
        bull_votes.append("StochRSI")
    elif c["stoch_k"] < 50 and c["stoch_k"] < p["stoch_k"]:
        bear_votes.append("StochRSI")

    # 8. CCI (20)
    if c["cci"] > 40:
        bull_votes.append("CCI")
    elif c["cci"] < -40:
        bear_votes.append("CCI")

    # 9. 15m HTF Trend
    if htf_trend == 1:
        bull_votes.append("15m HTF")
    elif htf_trend == -1:
        bear_votes.append("15m HTF")

    # 10. Candle Action + Breakout/Sweep
    if c["close"] > c["open"] and (c["close"] > c["res_10"] or (c["low"] < c["sup_10"] and c["close"] > c["sup_10"])):
        bull_votes.append("Breakout/Sweep")
    elif c["close"] < c["open"] and (c["close"] < c["sup_10"] or (c["high"] > c["res_10"] and c["close"] < c["res_10"])):
        bear_votes.append("Breakdown/Sweep")

    # 11. Bollinger-Keltner Volatility
    if c["close"] > c["bb_upper"]:
        bull_votes.append("BB Release")
    elif c["close"] < c["bb_lower"]:
        bear_votes.append("BB Release")

    # 12. Volume Confirmation
    if c["vol_ratio"] >= 1.2:
        if c["close"] > c["open"]:
            bull_votes.append(f"Vol {round(c['vol_ratio'], 1)}x")
        elif c["close"] < c["open"]:
            bear_votes.append(f"Vol {round(c['vol_ratio'], 1)}x")

    is_long = len(bull_votes) >= MIN_CONFLUENCE_VOTES and len(bull_votes) > len(bear_votes) + 2 and c["close"] > c["open"]
    is_short = len(bear_votes) >= MIN_CONFLUENCE_VOTES and len(bear_votes) > len(bull_votes) + 2 and c["close"] < c["open"]

    if not is_long and not is_short:
        return None, live_spot

    active_votes = bull_votes if is_long else bear_votes
    score = min(round(7.8 + (len(active_votes) * 0.2), 1), 9.9)
    next_res = round(htf_res if (htf_res and htf_res > live_spot + 20) else (live_spot + max(c["atr"] * 4.0, 65.0)), 1)
    next_sup = round(htf_sup if (htf_sup and htf_sup < live_spot - 20) else (live_spot - max(c["atr"] * 4.0, 65.0)), 1)

    return {
        "is_long": is_long,
        "opt_type": "CE" if is_long else "PE",
        "accuracy": score,
        "votes": len(active_votes),
        "vote_list": " • ".join(active_votes[:6]),
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1),
        "cci": round(float(c["cci"]), 1),
        "room_pts": max(round((next_res - live_spot) if is_long else (live_spot - next_sup), 1), 40.0),
    }, live_spot


def build_single_combined_message(sig, tiers, pcr, spot_tgts, expiry_str, abhi):
    badge = "🟢" if sig["is_long"] else "🔴"
    action = "BUY CALL (CE)" if sig["is_long"] else "BUY PUT (PE)"

    lines = [
        f"{badge} <b>SINGLE CONFIRMED SIGNAL — {action} ({sig['accuracy']}/10)</b>",
        f"🗳️ <b>Confluence:</b> {sig['votes']}/12 Indicators Confirm | PCR: <b>{pcr}</b>",
        f"📊 <b>NIFTY Spot:</b> <b>{sig['nifty_spot']}</b> | Spot T1/T2/T3: {spot_tgts[0]} / {spot_tgts[1]} / {spot_tgts[2]}",
        f"📈 ADX: {sig['adx']} | RSI: {sig['rsi']} | CCI: {sig['cci']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    for t_name in ["ATM", "OTM", "ITM"]:
        if t_name not in tiers:
            continue
        q = tiers[t_name]
        lines.extend([
            f"🎯 <b>{t_name} LIVE:</b> <code>{q['symbol']}</code> @ <b>Rs {q['ltp']}</b> (Delta {q['delta']})",
            f"   ⚡ T1: <b>Rs {q['t1']}</b> | ✅ T2: <b>Rs {q['t2']}</b> | 🏆 T3: <b>Rs {q['t3']}</b>",
            f"   🛡️ Strict SL: <b>Rs {q['sl']}</b> (-{q['sl_pts']} pts) | OI: {q['oi']:,}",
            "",
        ])

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"✅ <b>Confirmed By:</b> {sig['vote_list']}",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>T1 hit hote hi 50% book karein aur SL cost par shift karein!</i>"
    ])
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
            f"🚀 <b>JS ALGO NIFTY PRO (ALL-INDICATOR ENGINE) — ONLINE</b>\n"
            f"📅 {abhi.strftime('%d-%b-%Y')} | Expiry: <b>{expiry_str}</b>\n"
            f"⚙️ <b>12 Indicators Voting + Live ATM / OTM / ITM Prices</b>"
        )
        st["morning_ping"] = True
        save_state(st)

    start_ts = time.time()
    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_all_indicators(smart_api)
        if sig:
            bucket = f"{sig['opt_type']}_{abhi.hour}_{abhi.minute // 30}"
            if bucket not in st["sent_signals"]:
                tiers, pcr, spot_tgts = scan_live_option_tiers(
                    smart_api, current_opts, sig["nifty_spot"], expiry_dt, sig
                )
                if tiers:
                    msg = build_single_combined_message(sig, tiers, pcr, spot_tgts, expiry_str, abhi)
                    send_telegram(msg)
                    st["sent_signals"][bucket] = abhi.strftime("%H:%M:%S")
                    save_state(st)
        else:
            logging.info("NIFTY Spot %s — Waiting for 7/12 indicator consensus...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)


if __name__ == "__main__":
    run_bot()
