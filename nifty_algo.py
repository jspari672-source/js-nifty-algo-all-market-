import os
import time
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

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

MIN_OTM_PREMIUM = 5.5
MAX_OTM_PREMIUM = 22.0
IDEAL_OTM_PREMIUM = 11.5

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 25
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


def safe_ltp_fetch(smart_api, exchange, sym, tok):
    for _ in range(2):
        try:
            time.sleep(0.55)
            res = smart_api.ltpData(exchange, sym, tok)
            if res and res.get("status") and res.get("data"):
                return float(res["data"]["ltp"])
        except Exception as e:
            if "exceeding access rate" in str(e).lower():
                time.sleep(2.0)
            else:
                break
    return None


def fetch_itm_atm_otm_quotes(smart_api, current_opts, nifty_ltp, opt_type):
    """Ek hi direction ke liye ITM, ATM, aur OTM teeno strikes nikalta hai."""
    atm_strike = round(nifty_ltp / 50) * 50
    sub = current_opts[current_opts["symbol"].str.endswith(opt_type)].copy()
    if sub.empty:
        return None

    if opt_type == "CE":
        itm_strike = atm_strike - 150
        otm_candidates = sub[
            (sub["strike_num"] >= atm_strike + 200) & (sub["strike_num"] <= atm_strike + 1400)
        ].sort_values("strike_num", ascending=True)
    else:
        itm_strike = atm_strike + 150
        otm_candidates = sub[
            (sub["strike_num"] <= atm_strike - 200) & (sub["strike_num"] >= atm_strike - 1400)
        ].sort_values("strike_num", ascending=False)

    # 1. ITM Quote
    itm_quote = None
    itm_row = sub[sub["strike_num"] == itm_strike]
    if not itm_row.empty:
        r = itm_row.iloc[0]
        ltp = safe_ltp_fetch(smart_api, "NFO", r["symbol"], r["token"])
        if ltp and ltp > 0:
            itm_quote = {"symbol": r["symbol"], "strike": int(itm_strike), "ltp": round(ltp, 2)}

    # 2. ATM Quote
    atm_quote = None
    atm_row = sub[sub["strike_num"] == atm_strike]
    if not atm_row.empty:
        r = atm_row.iloc[0]
        ltp = safe_ltp_fetch(smart_api, "NFO", r["symbol"], r["token"])
        if ltp and ltp > 0:
            atm_quote = {"symbol": r["symbol"], "strike": int(atm_strike), "ltp": round(ltp, 2)}

    # 3. OTM Low-Premium Quote (Rs 5.5 - Rs 22)
    matched_otm = []
    for _, row in otm_candidates.head(8).iterrows():
        ltp = safe_ltp_fetch(smart_api, "NFO", row["symbol"], row["token"])
        if ltp is None:
            continue
        if MIN_OTM_PREMIUM <= ltp <= MAX_OTM_PREMIUM:
            matched_otm.append({
                "symbol": row["symbol"],
                "strike": int(row["strike_num"]),
                "ltp": round(ltp, 2),
                "diff": abs(ltp - IDEAL_OTM_PREMIUM)
            })
            if len(matched_otm) >= 2:
                break
        elif ltp < MIN_OTM_PREMIUM:
            break

    otm_quote = None
    if matched_otm:
        matched_otm.sort(key=lambda x: x["diff"])
        otm_quote = matched_otm[0]

    if not (itm_quote or atm_quote or otm_quote):
        return None

    return {"ITM": itm_quote, "ATM": atm_quote, "OTM": otm_quote}


def analyze_nifty_early_smc(smart_api):
    abhi = now_ist()
    to_date = abhi.strftime("%Y-%m-%d %H:%M")
    from_date = (abhi - timedelta(days=3)).strftime("%Y-%m-%d 09:15")

    try:
        res = smart_api.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": "THREE_MINUTE",
            "fromdate": from_date,
            "todate": to_date
        })
    except Exception as e:
        logging.warning("Candle API rate wait: %s", e)
        time.sleep(2.0)
        return None, None

    if not res or not res.get("status") or not res.get("data"):
        return None, None

    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    if len(df) < 60:
        return None, None

    live_spot = round(float(df.iloc[-1]["close"]), 2)
    df_closed = df.iloc[:-1].reset_index(drop=True)
    df_closed = add_indicators(df_closed)

    c = df_closed.iloc[-1]
    p = df_closed.iloc[-2]
    live_c = df.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.30:
        return None, live_spot
    if c_body > (2.0 * c["atr"]):
        return None, live_spot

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
        return None, live_spot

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
        return None, live_spot

    is_long = long_confirmed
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
        "is_long": is_long,
        "buy_opt": "CE" if is_long else "PE",
        "sell_opt": "PE" if is_long else "CE",
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]),
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1)
    }, live_spot


def calc_delta_targets(entry, atr, delta):
    """ATR aur Option Delta ke hisaab se T1, T2, T3 aur SL calculate karta hai."""
    spot_move_t1 = max(atr * 1.4, 20.0)
    spot_move_t2 = max(atr * 2.3, 35.0)
    spot_move_t3 = max(atr * 3.5, 55.0)
    spot_risk_sl = max(atr * 0.9, 12.0)

    p1 = max(round(spot_move_t1 * delta, 1), 2.5)
    p2 = max(round(spot_move_t2 * delta, 1), 5.0)
    p3 = max(round(spot_move_t3 * delta, 1), 8.0)
    sl_pts = max(round(spot_risk_sl * delta, 1), 2.5)

    sl_price = max(round(entry - sl_pts, 1), 1.0)
    return sl_price, round(entry + p1, 1), p1, round(entry + p2, 1), p2, round(entry + p3, 1), p3


def format_buy_block(label, quote, atr, delta):
    if not quote:
        return f"• <b>{label}:</b> Strike range ke bahar"
    e = quote["ltp"]
    sl_p, t1, p1, t2, p2, t3, p3 = calc_delta_targets(e, atr, delta)
    return (
        f"🔹 <b>{label} (Delta ~{delta}):</b> <code>{quote['symbol']}</code>\n"
        f"   💰 Entry: <b>Rs {e}</b> | 🛡️ SL: Rs {sl_p}\n"
        f"   🎯 T1: Rs {t1} (+{p1} pts) | T2: Rs {t2} (+{p2} pts) | T3: Rs {t3} (+{p3} pts)"
    )


def format_sell_block(label, quote, atr, delta):
    if not quote:
        return f"• <b>{label}:</b> Strike range ke bahar"
    e = quote["ltp"]
    sl_pts = max(round(max(atr * 1.1, 15.0) * delta, 1), 3.0)
    sl_p = round(e + sl_pts, 1)
    t1 = max(round(e * 0.65, 1), 1.0)
    t2 = max(round(e * 0.35, 1), 0.5)
    return (
        f"🔸 <b>{label} SELL:</b> <code>{quote['symbol']}</code>\n"
        f"   💰 Sell Entry: <b>Rs {e}</b> | 🛡️ SL: Rs {sl_p} | 🎯 Targets: Rs {t1} -> Rs {t2}"
    )


def build_alert_message(sig, buy_quotes, sell_quotes, expiry_str, abhi):
    is_long = sig["is_long"]
    icon = "🟢" if is_long else "🔴"
    trend_label = "BULLISH UPTREND" if is_long else "BEARISH DOWNTREND"
    buy_title = "BUY CALL (CE)" if is_long else "BUY PUT (PE)"
    sell_title = "SELL PUT (PE)" if is_long else "SELL CALL (CE)"
    atr = sig["atr"]

    spot_t1 = round(sig["nifty_spot"] + (1 if is_long else -1) * max(atr * 1.4, 20.0), 1)
    spot_t2 = round(sig["nifty_spot"] + (1 if is_long else -1) * max(atr * 2.3, 35.0), 1)

    lines = [
        f"{icon} <b>JS ALGO A-TO-Z OPTIONS ({sig['accuracy']}/10)</b>",
        f"📊 <b>{trend_label}</b> | Spot: <b>{sig['nifty_spot']}</b>",
        f"📈 <b>Projected Spot Move:</b> {spot_t1} -> {spot_t2} (ATR: {atr})",
        f"📅 Expiry: {expiry_str} | ADX: {sig['adx']} | RSI: {sig['rsi']}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🚀 <b>1. OPTION BUY ({buy_title}) — ITM / ATM / OTM:</b>",
        format_buy_block("ITM", buy_quotes.get("ITM"), atr, 0.65),
        format_buy_block("ATM", buy_quotes.get("ATM"), atr, 0.50),
        format_buy_block("OTM Low-Prem", buy_quotes.get("OTM"), atr, 0.22),
        "━━━━━━━━━━━━━━━━━━━━",
        f"🛡️ <b>2. OPTION SELL ({sell_title}) — Theta Decay:</b>",
        format_sell_block("ATM", sell_quotes.get("ATM") if sell_quotes else None, atr, 0.50),
        format_sell_block("OTM Safe", sell_quotes.get("OTM") if sell_quotes else None, atr, 0.22),
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>SMC Setup:</b> {sig['setup_text']}",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>Delta + ATR estimate hai; T1 par partial profit book karke SL cost par laayein.</i>"
    ]
    return "\n".join(lines)


def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    smart_api = login_angel_one()
    current_opts, expiry_str = load_nifty_options_master()

    # Silent mode: sirf GitHub logs mein print hoga, Telegram par sirf asli trade signals aayenge
    logging.info("JS NIFTY A-to-Z Options Bot Online | Expiry: %s", expiry_str)

    start_ts = time.time()
    last_signal_key = None

    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_nifty_early_smc(smart_api)
        if sig:
            sig_key = f"{sig['buy_opt']}_{sig['setup_text']}"
            if sig_key != last_signal_key:
                buy_quotes = fetch_itm_atm_otm_quotes(
                    smart_api, current_opts, sig["nifty_spot"], sig["buy_opt"]
                )
                sell_quotes = fetch_itm_atm_otm_quotes(
                    smart_api, current_opts, sig["nifty_spot"], sig["sell_opt"]
                )
                if buy_quotes:
                    msg = build_alert_message(sig, buy_quotes, sell_quotes, expiry_str, abhi)
                    send_telegram(msg)
                    last_signal_key = sig_key
        else:
            logging.info("NIFTY Spot %s — Scanning 3-Min A-to-Z SMC...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed cleanly.")


if __name__ == "__main__":
    run_bot()
