#!/usr/bin/env python3
"""
JS ALGO PRO SMC (9.0/10) — Advance NIFTY Options Scanner (No Angel One ID Required)
Includes:
- Exact Telegram format matching JS ALGO PRO SMC
- Liquidity Sweep + MACD + Supertrend + EMA 50 confirmation
- Black-Scholes Greeks (Delta, Gamma, Theta) & Spot-to-Premium Move Calculator
- Advance Reversal & Pullback Zones (PDH/PDL, ATR Daily Range, Swing High/Low)
- Zero Angel One API needed (uses yfinance + Telegram only)
"""

import datetime
import math
import os
import sys
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd
import yfinance as yf

# ======================= CONFIGURATION =======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()

SYMBOL = "^NSEI"             # NIFTY 50 Spot
STEP = 50                    # Strike step
LOT_SIZE = 75                # NIFTY Lot Size
RISK_FREE_RATE = 0.065       # ~6.5% RBI T-Bill proxy

MIN_PREMIUM = 6.0
MAX_PREMIUM = 20.0
SL_POINTS = 3.0
T1_POINTS = 4.0
T2_POINTS = 7.0
T3_POINTS = 10.5
# =============================================================


def ist_now():
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)


def next_expiry(now_ist):
    """Returns upcoming Tuesday expiry (NIFTY weekly)."""
    days_ahead = (1 - now_ist.weekday()) % 7  # 1 = Tuesday
    if days_ahead == 0 and now_ist.time() >= datetime.time(15, 30):
        days_ahead = 7
    return (now_ist + datetime.timedelta(days=days_ahead)).date()


# ------------------- BLACK-SCHOLES (A-TO-Z GREEKS) -----------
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
        theta = (
            -(spot * norm_pdf(d1) * iv) / (2.0 * math.sqrt(t_years))
            - r * strike * math.exp(-r * t_years) * norm_cdf(d2)
        ) / 365.0
    else:
        price = strike * math.exp(-r * t_years) * norm_cdf(-d2) - spot * norm_cdf(-d1)
        delta = norm_cdf(d1) - 1.0
        theta = (
            -(spot * norm_pdf(d1) * iv) / (2.0 * math.sqrt(t_years))
            + r * strike * math.exp(-r * t_years) * norm_cdf(-d2)
        ) / 365.0

    gamma = norm_pdf(d1) / (spot * iv * math.sqrt(t_years))
    return {
        "price": round(max(price, 0.05), 1),
        "delta": round(abs(delta), 3),
        "gamma": round(gamma, 5),
        "theta": round(theta, 2),
    }


def find_low_premium_strike(spot, exp_date, now_ist, iv, opt_type="PE"):
    atm = int(round(spot / STEP) * STEP)
    dte_days = max((exp_date - now_ist.date()).days, 0) + (
        max(0.0, (15.5 - (now_ist.hour + now_ist.minute / 60.0))) / 24.0
    )
    t_years = max(dte_days / 365.0, 1.0 / (365.0 * 24.0))

    best = None
    offsets = range(1, 22) if opt_type == "CE" else range(-1, -22, -1)
    for k in offsets:
        strike = atm + k * STEP
        g = bs_option(spot, strike, t_years, iv, opt_type=opt_type)
        if MIN_PREMIUM <= g["price"] <= MAX_PREMIUM:
            if best is None or abs(g["price"] - 12.0) < abs(best["price"] - 12.0):
                best = {"strike": strike, **g}
    return best


def required_spot_move(premium_pts, delta, gamma):
    delta = max(delta, 0.02)
    pts_linear = premium_pts / delta
    eff_delta = min(0.95, delta + 0.5 * gamma * pts_linear)
    return round(premium_pts / max(eff_delta, 0.02), 1)


# ------------------- INDICATORS ------------------------------
def calc_rsi(close, n=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - (100 / (1 + rs))).fillna(50)


def calc_adx(df, n=14):
    high, low, close = df["High"], df["Low"], df["Close"]
    plus_dm = (high - high.shift(1)).clip(lower=0)
    minus_dm = (low.shift(1) - low).clip(lower=0)
    plus_dm[plus_dm < minus_dm] = 0
    minus_dm[minus_dm < plus_dm] = 0
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * (plus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr)
    mdi = 100 * (minus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr)
    dx = 100 * ((pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan))
    return dx.ewm(alpha=1 / n, adjust=False).mean().fillna(0)


def calc_supertrend(df, period=10, mult=3.0):
    high, low, close = df["High"], df["Low"], df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    hl2 = (high + low) / 2.0
    upper = hl2 + mult * atr
    lower = hl2 - mult * atr
    trend = [1] * len(df)
    for i in range(1, len(df)):
        if close.iloc[i] > upper.iloc[i - 1]:
            trend[i] = 1
        elif close.iloc[i] < lower.iloc[i - 1]:
            trend[i] = -1
        else:
            trend[i] = trend[i - 1]
    return pd.Series(trend, index=df.index)


def calc_macd(close):
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    return macd, signal


def get_reversal_zones(spot):
    """Calculates PDH, PDL, Daily ATR expected range, and next round numbers."""
    zones = {"pdh": None, "pdl": None, "atr_day": 180.0, "exp_hi": spot + 180, "exp_lo": spot - 180}
    try:
        ddf = yf.download(SYMBOL, period="1mo", interval="1d", progress=False)
        if not ddf.empty and len(ddf) >= 15:
            if isinstance(ddf.columns, pd.MultiIndex):
                ddf.columns = ddf.columns.get_level_values(0)
            prev_day = ddf.iloc[-2]
            today_open = float(ddf["Open"].iloc[-1])
            pdh = float(prev_day["High"])
            pdl = float(prev_day["Low"])
            tr = pd.concat([
                ddf["High"] - ddf["Low"],
                (ddf["High"] - ddf["Close"].shift(1)).abs(),
                (ddf["Low"] - ddf["Close"].shift(1)).abs(),
            ], axis=1).max(axis=1)
            atr_day = float(tr.rolling(14).mean().iloc[-2])
            zones = {
                "pdh": round(pdh, 1),
                "pdl": round(pdl, 1),
                "atr_day": round(atr_day, 1),
                "exp_hi": round(today_open + atr_day, 1),
                "exp_lo": round(today_open - atr_day, 1),
            }
    except Exception:
        pass
    return zones


def get_india_vix_iv():
    try:
        v = yf.download("^INDIAVIX", period="5d", interval="15m", progress=False)
        if not v.empty:
            val = float(v["Close"].iloc[-1].item() if hasattr(v["Close"].iloc[-1], "item") else v["Close"].iloc[-1])
            return max(0.08, min(0.45, val / 100.0))
    except Exception:
        pass
    return 0.14


# ------------------- TELEGRAM --------------------------------
def send_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[NO TELEGRAM]\n" + text)
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
    }).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status == 200
    except Exception as exc:
        print(f"Telegram error: {exc}", file=sys.stderr)
        return False


# ------------------- MAIN SCAN -------------------------------
def main():
    now_ist = ist_now()
    df = yf.download(SYMBOL, period="5d", interval="5m", progress=False)
    if df.empty or len(df) < 60:
        print("Insufficient NIFTY data.")
        return

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df["EMA50"] = df["Close"].ewm(span=50, adjust=False).mean()
    df["RSI"] = calc_rsi(df["Close"])
    df["ADX"] = calc_adx(df)
    df["ST"] = calc_supertrend(df)
    df["MACD"], df["MACD_SIG"] = calc_macd(df["Close"])

    last = df.iloc[-1]
    spot = float(last["Close"])
    adx_val = float(last["ADX"])
    rsi_val = float(last["RSI"])
    ema50 = float(last["EMA50"])
    st_dir = int(last["ST"])
    macd_bull = float(last["MACD"]) > float(last["MACD_SIG"])
    macd_bear = float(last["MACD"]) < float(last["MACD_SIG"])

    # Liquidity Sweep Detection (last 10 candles high/low)
    recent_high = float(df["High"].iloc[-11:-1].max())
    recent_low = float(df["Low"].iloc[-11:-1].min())
    sweep_bear = float(last["High"]) > recent_high and float(last["Close"]) < recent_high
    sweep_bull = float(last["Low"]) < recent_low and float(last["Close"]) > recent_low

    opt_type = direction = None
    if (sweep_bear or (spot < ema50 and st_dir == -1)) and macd_bear and st_dir == -1 and spot < ema50:
        opt_type, direction = "PE", "BUY PUT (PE)"
    elif (sweep_bull or (spot > ema50 and st_dir == 1)) and macd_bull and st_dir == 1 and spot > ema50:
        opt_type, direction = "CE", "BUY CALL (CE)"

    if not opt_type:
        print(f"[{now_ist.strftime('%H:%M IST')}] No confirmed SMC setup. Spot={spot:.1f}, ADX={adx_val:.1f}, RSI={rsi_val:.1f}")
        return

    exp_date = next_expiry(now_ist)
    exp_str = exp_date.strftime("%d-%b-%Y")
    exp_sym = exp_date.strftime("%d%b%y").upper()
    iv = get_india_vix_iv()
    zones = get_reversal_zones(spot)

    pick = find_low_premium_strike(spot, exp_date, now_ist, iv, opt_type=opt_type)
    if not pick:
        print("No strike found in Rs 6 - Rs 20 range.")
        return

    entry = pick["price"]
    t1 = round(entry + T1_POINTS, 1)
    t2 = round(entry + T2_POINTS, 1)
    t3 = round(entry + T3_POINTS, 1)
    sl = round(max(entry - SL_POINTS, 0.5), 1)

    spot_t1 = required_spot_move(T1_POINTS, pick["delta"], pick["gamma"])
    spot_t2 = required_spot_move(T2_POINTS, pick["delta"], pick["gamma"])
    spot_t3 = required_spot_move(T3_POINTS, pick["delta"], pick["gamma"])
    spot_sl = required_spot_move(SL_POINTS, pick["delta"], pick["gamma"])

    strike_name = f"NIFTY{exp_sym}{pick['strike']}{opt_type}"
    setup_label = "Liquidity Sweep" if (sweep_bear or sweep_bull) else "SMC Trend Continuation"
    move_word = "upar" if opt_type == "CE" else "neeche"
    next_res = zones["pdh"] if zones["pdh"] else zones["exp_hi"]
    next_sup = zones["pdl"] if zones["pdl"] else zones["exp_lo"]

    msg = (
        f"🔴 JS ALGO PRO SMC (9.0/10)\n\n"
        f"📊 NIFTY: {direction}\n"
        f"📅 Expiry: {exp_str}\n"
        f"🎯 Spot: {spot:.1f} | ADX: {adx_val:.1f} | RSI: {rsi_val:.1f}\n\n"
        f"💎 LOW PREMIUM (Rs 6 - Rs 20):\n"
        f"   📌 Strike: {strike_name}\n"
        f"   💰 Entry: Rs {entry:.1f}\n"
        f"   ⚡ T1: Rs {t1:.1f} (+{T1_POINTS:.1f})  [~{spot_t1} pt {move_word}]\n"
        f"   ⚡ T2: Rs {t2:.1f} (+{T2_POINTS:.1f})  [~{spot_t2} pt {move_word}]\n"
        f"   ⚡ T3: Rs {t3:.1f} (+{T3_POINTS:.1f})  [~{spot_t3} pt {move_word}]\n"
        f"   🛡️ Strict SL: Rs {sl:.1f} (-{SL_POINTS:.1f} pts)  [~{spot_sl} pt ulta]\n\n"
        f"🧭 REVERSAL & RANGE ZONES:\n"
        f"   • PDH (Resistance): {next_res} | PDL (Support): {next_sup}\n"
        f"   • Swing Zone: {recent_low:.1f} - {recent_high:.1f}\n"
        f"   • Day ATR Range: {zones['exp_lo']} - {zones['exp_hi']} (ATR ~{zones['atr_day']})\n"
        f"   • Greeks: Delta {pick['delta']} | Theta Rs {pick['theta']}/day\n\n"
        f"📐 Setup: {setup_label}\n"
        f"✅ Confirm: MACD + Supertrend + EMA 50\n"
        f"⏰ Time: {now_ist.strftime('%d-%b-%Y %I:%M:%S %p IST')}"
    )
    send_telegram(msg)


if __name__ == "__main__":
    main()
