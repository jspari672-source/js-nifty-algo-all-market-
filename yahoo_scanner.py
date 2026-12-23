import os
import time
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import yfinance as yf

# JS ALGO PRO SMC NIFTY 50 OPTIONS BOT (signal only, order nahi lagata)
# Yahoo Finance data. Sirf Nifty spot signal, option premium nahi
BOT_TOKEN = os.getenv("TELEGRAM_TOKEN", "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 45
MAX_SESSION_SEC = 320

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def now_ist():
    return datetime.now(IST)


def is_market_hours(t):
    mins = t.hour * 60 + t.minute
    return t.weekday() < 5 and 555 <= mins <= 930


def send_telegram(message):
    print(message)
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("Telegram token / chat id missing")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=10
        )
        logging.info("Telegram Sent Status: %s", r.status_code)
    except Exception as e:
        logging.error("Telegram Error: %s", type(e).__name__)


def ewm(s, **kw):
    return s.ewm(adjust=False, **kw).mean()


def compute_supertrend(df, multiplier=3.0):
    hl2 = (df["high"] + df["low"]) / 2.0
    ub = hl2 + multiplier * df["atr"]
    lb = hl2 - multiplier * df["atr"]
    upper, lower = ub.copy(), lb.copy()
    st = pd.Series(1, index=df.index)
    close = df["close"]
    for i in range(1, len(df)):
        keep_u = not (ub.iloc[i] < upper.iloc[i - 1] or close.iloc[i - 1] > upper.iloc[i - 1])
        keep_l = not (lb.iloc[i] > lower.iloc[i - 1] or close.iloc[i - 1] < lower.iloc[i - 1])
        if keep_u:
            upper.iloc[i] = upper.iloc[i - 1]
        if keep_l:
            lower.iloc[i] = lower.iloc[i - 1]
        if st.iloc[i - 1] == 1:
            st.iloc[i] = -1 if close.iloc[i] < lower.iloc[i] else 1
        else:
            st.iloc[i] = 1 if close.iloc[i] > upper.iloc[i] else -1
    df["supertrend_dir"] = st
    return df


def add_indicators(df):
    c = df["close"]
    for n in (9, 15, 50):
        df[f"ema{n}"] = ewm(c, span=n)
    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)
    df["macd"] = ewm(c, span=12) - ewm(c, span=26)
    df["macd_sig"] = ewm(df["macd"], span=9)

    delta = c.diff()
    gain = ewm(delta.clip(lower=0), alpha=1 / 14)
    loss = ewm(-delta.clip(upper=0), alpha=1 / 14)
    df["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))

    prev = c.shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    df["atr"] = ewm(tr, alpha=1 / 14)
    df = compute_supertrend(df)

    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    atr = df["atr"].replace(0, np.nan)
    pdi = 100 * ewm(pdm, alpha=1 / 14) / atr
    mdi = 100 * ewm(mdm, alpha=1 / 14) / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = ewm(dx, alpha=1 / 14)
    return df


def ema_crossed(df, long, lookback=4):
    for i in range(1, lookback + 1):
        cur, prev = df.iloc[-i], df.iloc[-i - 1]
        if long and prev["ema9"] <= prev["ema15"] and cur["ema9"] > cur["ema15"]:
            return True
        if not long and prev["ema9"] >= prev["ema15"] and cur["ema9"] < cur["ema15"]:
            return True
    return False


def detect_liquidity_sweep(df):
    c1, c2 = df.iloc[-1], df.iloc[-2]
    sup, res = c1["sup_channel"], c1["res_channel"]
    bull = any(x["low"] < sup and x["close"] > sup for x in (c1, c2)) and c1["close"] > c1["open"]
    bear = any(x["high"] > res and x["close"] < res for x in (c1, c2)) and c1["close"] < c1["open"]
    return bull, bear


def detect_engulfing(df):
    c, p = df.iloc[-1], df.iloc[-2]
    p_body = abs(p["close"] - p["open"])
    big = p_body > 0 and abs(c["close"] - c["open"]) >= 1.1 * p_body
    bull = (big and p["close"] < p["open"] and c["close"] > c["open"]
            and c["open"] <= p["close"] and c["close"] >= p["open"])
    bear = (big and p["close"] > p["open"] and c["close"] < c["open"]
            and c["open"] >= p["close"] and c["close"] <= p["open"])
    return bull, bear


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull = bear = False
    for i in range(max(2, len(df) - 7), len(df) - 2):
        a, b = df.iloc[i - 2], df.iloc[i]
        if (b["low"] > a["high"] and c["low"] <= b["low"]
                and c["close"] > a["high"] and c["close"] > c["open"]):
            bull = True
        if (b["high"] < a["low"] and c["high"] >= b["high"]
                and c["close"] < a["low"] and c["close"] < c["open"]):
            bear = True
    return bull, bear


def detect_fibo(df):
    recent, c = df.iloc[-25:-1], df.iloc[-1]
    hi, lo = recent["high"].max(), recent["low"].min()
    rng = hi - lo
    if rng <= 0:
        return False, False
    bull = (c["ema9"] > c["ema15"] and hi - 0.650 * rng <= c["low"] <= hi - 0.382 * rng
            and c["close"] > c["open"] and c["close"] >= c["ema15"])
    bear = (c["ema9"] < c["ema15"] and lo + 0.382 * rng <= c["high"] <= lo + 0.650 * rng
            and c["close"] < c["open"] and c["close"] <= c["ema15"])
    return bull, bear


def fetch_candles():
    raw = yf.Ticker("^NSEI").history(period="5d", interval="1m")
    if raw.empty:
        return None
    raw.index = raw.index.tz_convert("Asia/Kolkata")
    raw.columns = [x.lower() for x in raw.columns]
    if now_ist() - raw.index[-1] > timedelta(minutes=6):
        logging.warning("Yahoo data purana hai (%s), skip", raw.index[-1])
        return None
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    return raw.resample("3min").agg(agg).dropna().reset_index(drop=True)


def analyze():
    try:
        df = fetch_candles()
    except Exception as e:
        logging.warning("Yahoo fetch error: %s", e)
        return None
    if df is None:
        return None
    if len(df) < 60:
        return None

    d = add_indicators(df.iloc[:-1].reset_index(drop=True))
    c, p, live = d.iloc[-1], d.iloc[-2], df.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd",
           "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None

    rng = c["high"] - c["low"]
    body = abs(c["close"] - c["open"])
    if rng <= 0 or body / rng < 0.30 or body > 2.0 * c["atr"]:
        logging.info("Candle filter se reject (body chhoti ya bahut badi)")
        return None

    sweep = detect_liquidity_sweep(d)
    engulf = detect_engulfing(d)
    fvg = detect_fvg_retest(d)
    fibo = detect_fibo(d)

    for long in (True, False):
        i = 0 if long else 1
        sign = 1 if long else -1
        # sign se CALL aur PUT ki conditions ek hi jagah check hoti hain
        above = lambda a, b: (a - b) * sign > 0

        cross = ema_crossed(d, long) and above(c["ema9"], c["ema15"])
        level = c["res_channel"] if long else c["sup_channel"]
        p_level = p["res_channel"] if long else p["sup_channel"]
        sr_break = above(c["close"], level) and not above(p["close"], p_level)
        push = (above(c["ema9"], c["ema15"]) and above(c["close"], c["ema9"])
                and not above(p["close"], p["ema9"]))

        trigger = cross or sr_break or push or sweep[i] or engulf[i] or fvg[i] or fibo[i]
        macd_ok = above(c["macd"], c["macd_sig"]) or sweep[i] or engulf[i]
        trend_ok = c["supertrend_dir"] == sign or above(c["close"], c["ema50"]) or sweep[i]
        adx_ok = c["adx"] > 16.0 or any(sweep) or any(engulf)
        live_ok = (live["close"] - c["close"]) * sign >= -0.35 * c["atr"]
        rsi_ok = (40 <= c["rsi"] <= 73) if long else (27 <= c["rsi"] <= 60)
        colour_ok = above(c["close"], c["open"])

        logging.info("%s ADX=%.1f RSI=%.1f trig=%s macd=%s trend=%s adx=%s live=%s rsi=%s candle=%s",
                     "CE" if long else "PE", c["adx"], c["rsi"], trigger, macd_ok,
                     trend_ok, adx_ok, live_ok, rsi_ok, colour_ok)

        if not all([trigger, macd_ok, trend_ok, adx_ok, live_ok, rsi_ok, colour_ok]):
            continue

        score = 8.4
        setups = []
        for hit, name, pts in [
            (sweep[i], "Liquidity Sweep", 0.6),
            (engulf[i], "SMC Engulfing OB", 0.5),
            (fvg[i], "FVG Retest", 0.5),
            (fibo[i], "Fibo 61.8% Pocket", 0.5),
            (cross or push, "EMA 9/15 Cross", 0.3),
            (sr_break, "SR(10) Breakout", 0.4),
        ]:
            if hit:
                setups.append(name)
                score += pts
        if c["adx"] >= 21:
            score += 0.3

        return {
            "direction": "BUY CALL (CE)" if long else "BUY PUT (PE)",
            "opt_type": "CE" if long else "PE",
            "score": min(round(score, 1), 9.9),
            "setup": " + ".join(setups[:3]),
            "spot": round(float(live["close"]), 2),
            "adx": round(float(c["adx"]), 1),
            "rsi": round(float(c["rsi"]), 1),
            "atr": float(c["atr"]),
            "support": round(float(d["low"].tail(20).min()), 1),
            "resistance": round(float(d["high"].tail(20).max()), 1),
            "sign": sign
        }
    return None


def build_message(sig):
    spot, sign, atr = sig["spot"], sig["sign"], sig["atr"]
    icon = "🟢" if sign == 1 else "🔴"
    lines = [
        f"{icon} <b>JS ALGO PRO SMC ({sig['score']}/10)</b>",
        "",
        f"📊 <b>NIFTY:</b> {sig['direction']}",
        f"🎯 <b>Spot:</b> {spot} | ADX: {sig['adx']} | RSI: {sig['rsi']}",
        f"🧱 Support: {sig['support']} | Resistance: {sig['resistance']}",
        "",
        "<b>NIFTY levels (ATR hisaab, guarantee nahi):</b>",
    ]
    lines += [f"   ⚡ T{n}: {round(spot + sign * m * atr, 1)}" for n, m in enumerate((1.0, 2.0, 3.0), 1)]
    lines += [
        f"   🛡️ SL: {round(spot - sign * 1.0 * atr, 1)}",
        "",
        f"📐 Setup: {sig['setup']}",
        "✅ Confirm: MACD + Supertrend + EMA 50",
        f"⏰ Time: {now_ist().strftime('%d-%b-%Y %I:%M:%S %p IST')}"
    ]
    return "\n".join(lines)


def run_bot():
    if not is_market_hours(now_ist()):
        logging.info("Market closed. Bot exiting.")
        return

    start = time.time()
    last_key = None
    while time.time() - start < MAX_SESSION_SEC and is_market_hours(now_ist()):
        sig = analyze()
        if sig:
            key = f"{sig['direction']}_{sig['setup']}"
            if key != last_key:
                send_telegram(build_message(sig))
                last_key = key
        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed.")


if __name__ == "__main__":
    run_bot()
