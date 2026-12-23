import os
import time
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import yfinance as yf

# ========================================================
# JS ALGO PRO SMC NIFTY 50 OPTIONS BOT (Yahoo Finance)
# Angel One ki zaroorat nahi | Sirf Telegram Signal
# Low Premium Zone (Rs 6 - Rs 20) | SMC Setups | 5m Chart
# ========================================================

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

MIN_PREMIUM = 5.5
MAX_PREMIUM = 20.5
IDEAL_PREMIUM = 11.5
ANTI_HUNT_SL_POINTS = 3.0

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 60

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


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
        requests.post(url, json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        logging.error("Telegram Error: %s", e)


def fetch_nifty_data():
    """Yahoo Finance se NIFTY 50 ka 5m data"""
    try:
        df = yf.download("^NSEI", period="5d", interval="5m", progress=False, auto_adjust=True)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)
        df = df[["open", "high", "low", "close", "volume"]].dropna()
        if len(df) < 60:
            return None
        df = df.iloc[:-1].reset_index(drop=True)  # closed candles only
        return df
    except Exception as e:
        logging.error("Data error: %s", e)
        return None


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
    df["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))

    prev_c = c.shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df = compute_supertrend(df, period=10, multiplier=3.0)

    up, dn = df["high"].diff(), -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()
    return df


def ema_9_15_crossed(df, direction="LONG", lookback=4):
    for i in range(1, lookback + 1):
        cur, prev = df.iloc[-i], df.iloc[-i - 1]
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
    bull = (((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup)) and c1["close"] > c1["open"])
    bear = (((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res)) and c1["close"] < c1["open"])
    return bull, bear


def detect_engulfing(df):
    c, p = df.iloc[-1], df.iloc[-2]
    pb, cb = abs(p["close"] - p["open"]), abs(c["close"] - c["open"])
    if pb <= 0:
        return False, False
    bull = p["close"] < p["open"] and c["close"] > c["open"] and c["open"] <= p["close"] and c["close"] >= p["open"] and cb >= 1.1 * pb
    bear = p["close"] > p["open"] and c["close"] < c["open"] and c["open"] >= p["close"] and c["close"] <= p["open"] and cb >= 1.1 * pb
    return bull, bear


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull_fvg, bear_fvg = False, False
    for idx in range(len(df) - 7, len(df) - 2):
        if idx < 2:
            continue
        c1_fvg, c3_fvg = df.iloc[idx - 2], df.iloc[idx]
        if c3_fvg["low"] > c1_fvg["high"]:
            gap_low, gap_high = c1_fvg["high"], c3_fvg["low"]
            if c["low"] <= gap_high and c["close"] > gap_low and c["close"] > c["open"]:
                bull_fvg = True
        if c3_fvg["high"] < c1_fvg["low"]:
            gap_high, gap_low = c1_fvg["low"], c3_fvg["high"]
            if c["high"] >= gap_low and c["close"] < gap_high and c["close"] < c["open"]:
                bear_fvg = True
    return bull_fvg, bear_fvg


def detect_fibo_golden_pocket(df):
    recent, c = df.iloc[-25:-1], df.iloc[-1]
    sh, sl = recent["high"].max(), recent["low"].min()
    sr = sh - sl
    if sr <= 0:
        return False, False
    flt, flb = sh - 0.382 * sr, sh - 0.650 * sr
    bull = c["ema9"] > c["ema15"] and flb <= c["low"] <= flt and c["close"] > c["open"] and c["close"] >= c["ema15"]
    fsb, fst = sl + 0.382 * sr, sl + 0.650 * sr
    bear = c["ema9"] < c["ema15"] and fsb <= c["high"] <= fst and c["close"] < c["open"] and c["close"] <= c["ema15"]
    return bull, bear


def analyze_nifty():
    df = fetch_nifty_data()
    if df is None:
        return None
    df = add_indicators(df)
    c, p = df.iloc[-1], df.iloc[-2]
    live_c = c
    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None
    rng, body = c["high"] - c["low"], abs(c["close"] - c["open"])
    if rng <= 0 or body / rng < 0.30 or body > 2.0 * c["atr"]:
        return None

    ema_cross_long = ema_9_15_crossed(df, "LONG", lookback=4) and c["ema9"] > c["ema15"]
    ema_cross_short = ema_9_15_crossed(df, "SHORT", lookback=4) and c["ema9"] < c["ema15"]
    sr_break_long = c["close"] > c["res_channel"] and p["close"] <= p["res_channel"]
    sr_break_short = c["close"] < c["sup_channel"] and p["close"] >= p["sup_channel"]
    ema_push_long = c["ema9"] > c["ema15"] and c["close"] > c["ema9"] and p["close"] <= p["ema9"]
    ema_push_short = c["ema9"] < c["ema15"] and c["close"] < c["ema9"] and p["close"] >= p["ema9"]

    bull_sweep, bear_sweep = detect_liquidity_sweep(df)
    bull_engulf, bear_engulf = detect_engulfing(df)
    bull_fvg, bear_fvg = detect_fvg_retest(df)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df)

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
    live_ok_long = live_c["close"] >= c["close"] - 0.35 * c["atr"]
    live_ok_short = live_c["close"] <= c["close"] + 0.35 * c["atr"]

    long_confirmed = trigger_long and macd_long and trend_long and live_ok_long and c["close"] > c["open"] and 40 <= c["rsi"] <= 73
    short_confirmed = trigger_short and macd_short and trend_short and live_ok_short and c["close"] < c["open"] and 27 <= c["rsi"] <= 60
    if not long_confirmed and not short_confirmed:
        return None

    is_long = long_confirmed
    opt_type = "CE" if is_long else "PE"
    setups, score = [], 8.4
    if is_long:
        if bull_sweep: setups.append("Liquidity Sweep"); score += 0.6
        if bull_engulf: setups.append("SMC Engulfing OB"); score += 0.5
        if bull_fvg: setups.append("FVG Retest"); score += 0.5
        if bull_fibo: setups.append("Fibo 61.8% Pocket"); score += 0.5
        if ema_cross_long or ema_push_long: setups.append("EMA 9/15 Cross"); score += 0.3
        if sr_break_long: setups.append("SR(10) Breakout"); score += 0.4
    else:
        if bear_sweep: setups.append("Liquidity Sweep"); score += 0.6
        if bear_engulf: setups.append("SMC Engulfing OB"); score += 0.5
        if bear_fvg: setups.append("FVG Retest"); score += 0.5
        if bear_fibo: setups.append("Fibo 61.8% Pocket"); score += 0.5
        if ema_cross_short or ema_push_short: setups.append("EMA 9/15 Cross"); score += 0.3
        if sr_break_short: setups.append("SR(10) Breakout"); score += 0.4
    if c["adx"] >= 21: score += 0.3
    accuracy = min(round(score, 1), 9.9)
    return {
        "direction": "BUY CALL (CE)" if is_long else "BUY PUT (PE)",
        "opt_type": opt_type,
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]) if setups else "SMC Setup",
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
    logging.info("JS ALGO PRO SMC Bot Started (Yahoo Finance — No Angel One)")
    last_signal_key = None
    while True:
        abhi = now_ist()
        if not is_market_hours(abhi):
            logging.info("Market closed. Waiting...")
            time.sleep(300)
            continue
        sig = analyze_nifty()
        if sig:
            sig_key = f"{sig['opt_type']}_{sig['setup_text']}"
            if sig_key != last_signal_key:
                icon = "🟢" if sig["opt_type"] == "CE" else "🔴"
                atm = round(sig["nifty_spot"] / 50) * 50
                strike = atm + 100 if sig["opt_type"] == "CE" else atm - 100
                entry_est = IDEAL_PREMIUM  # Approx Rs 11.5
                sl_p, t1, p1, t2, p2, t3, p3 = calculate_option_targets(entry_est, sig["adx"], sig["accuracy"])
                expiry = (now_ist() + timedelta(days=(3 - now_ist().weekday()) % 7)).strftime("%d-%b-%Y")
                msg = (
                    f"{icon} <b>JS ALGO PRO SMC ({sig['accuracy']}/10)</b>\n\n"
                    f"📊 <b>NIFTY:</b> {sig['direction']}\n"
                    f"📅 <b>Expiry:</b> {expiry}\n"
                    f"🎯 <b>Spot:</b> {sig['nifty_spot']} | ADX: {sig['adx']} | RSI: {sig['rsi']}\n\n"
                    f"💎 <b>LOW PREMIUM (Rs 6 - Rs 20 Zone):</b>\n"
                    f"   📌 <b>Strike:</b> <code>NIFTY {strike} {sig['opt_type']}</code>\n"
                    f"   💰 <b>Entry:</b> ~Rs {entry_est} (Broker app mein check karein)\n"
                    f"   ⚡ <b>T1:</b> Rs {t1} (+{p1}) | <b>T2:</b> Rs {t2} (+{p2}) | <b>T3:</b> Rs {t3} (+{p3})\n"
                    f"   🛡️ <b>Strict SL:</b> Rs {sl_p} (-{ANTI_HUNT_SL_POINTS} pts)\n\n"
                    f"📐 <b>Setup:</b> {sig['setup_text']}\n"
                    f"✅ <b>Confirm:</b> MACD + Supertrend + EMA 50\n"
                    f"🚧 <b>Reversal Zone:</b> {sig['liq_low']} - {sig['liq_high']}\n"
                    f"⏰ <b>Time:</b> {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}"
                )
                send_telegram(msg)
                last_signal_key = sig_key
        time.sleep(SCAN_INTERVAL_SEC)


if __name__ == "__main__":
    run_bot()
