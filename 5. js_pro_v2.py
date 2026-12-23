import os
import json
import time
import math
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timedelta, timezone

# ================= CONFIGURATION =================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio"
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or "8614440597"

STATE_FILE = "js_algo_pro_state.json"
MIN_PREMIUM = 6.0
MAX_PREMIUM = 20.0
SL_POINTS = 3.0
APPROX_OTM_DELTA = 0.16  # Low-premium OTM (Rs 6-20) ke liye typical delta estimate
COOLDOWN_MINUTES = 25
IST = timezone(timedelta(hours=5, minutes=30))


# ================= STATE & TELEGRAM =================
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"last_signal_ts": 0, "last_side": ""}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or "YOUR_" in TELEGRAM_BOT_TOKEN:
        print(message)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code != 200:
            print(f"Telegram Error ({r.status_code}): {r.text}")
        else:
            print("Telegram alert sent!")
    except Exception as e:
        print(f"Telegram error: {e}")


# ================= EXPIRY & STRIKE ENGINE (Rs 6 - Rs 20) =================
def get_next_nifty_expiry():
    now = datetime.now(IST)
    # Weekly expiry day (adjust weekday if NSE changes schedule)
    days_ahead = (1 - now.weekday()) % 7
    if days_ahead == 0 and (now.hour > 15 or (now.hour == 15 and now.minute >= 30)):
        days_ahead = 7
    expiry_dt = now + timedelta(days=days_ahead)
    return expiry_dt, expiry_dt.strftime("%d-%b-%Y"), expiry_dt.strftime("%d%b%y").upper()


def bs_option_price(spot, strike, t_years, r=0.07, sigma=0.14, opt_type="PE"):
    if t_years <= 0:
        return max(0.05, (spot - strike) if opt_type == "CE" else (strike - spot))
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma**2) * t_years) / (sigma * math.sqrt(t_years))
    d2 = d1 - sigma * math.sqrt(t_years)
    nd1 = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
    nd2 = 0.5 * (1 + math.erf(d2 / math.sqrt(2)))
    if opt_type == "CE":
        return spot * nd1 - strike * math.exp(-r * t_years) * nd2
    return strike * math.exp(-r * t_years) * (1 - nd2) - spot * (1 - nd1)


def find_low_premium_strike(spot, opt_type, expiry_dt, expiry_code):
    atm = int(round(spot / 50.0) * 50)
    offsets = range(50, 800, 50) if opt_type == "CE" else range(-50, -800, -50)
    days_left = max((expiry_dt - datetime.now(IST)).total_seconds() / 86400.0, 0.25)
    t_years = days_left / 365.0

    best_sym, best_price, best_diff = None, None, 999
    for off in offsets:
        strike = atm + off
        est = bs_option_price(spot, strike, t_years, opt_type=opt_type)
        if MIN_PREMIUM <= est <= MAX_PREMIUM:
            diff = abs(est - 12.0)  # Target near Rs 12 ideal premium
            if diff < best_diff:
                best_diff = diff
                best_sym = f"NIFTY{expiry_code}{strike}{opt_type}"
                best_price = round(est, 1)

    if not best_sym:
        fallback_strike = atm + (350 if opt_type == "CE" else -350)
        best_sym = f"NIFTY{expiry_code}{fallback_strike}{opt_type}"
        best_price = 12.0
    return best_sym, best_price


# ================= INDICATORS & SMC ENGINE =================
def calculate_indicators(df):
    close = df["Close"].squeeze()
    high = df["High"].squeeze()
    low = df["Low"].squeeze()
    vol = df["Volume"].squeeze()

    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["vol_ma20"] = vol.rolling(20).mean()

    candle_rng = (high - low).replace(0, np.nan)
    df["buy_pressure"] = ((close - low) / candle_rng).fillna(0.5)
    df["sell_pressure"] = ((high - close) / candle_rng).fillna(0.5)

    # MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()

    # RSI (14)
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ATR (14) & ADX (14)
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean()

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_di = 100 * (pd.Series(plus_dm, index=df.index).rolling(14).mean() / df["atr"])
    minus_di = 100 * (pd.Series(minus_dm, index=df.index).rolling(14).mean() / df["atr"])
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["adx"] = dx.rolling(14).mean()

    # Supertrend (10, 3)
    hl2 = (high + low) / 2
    atr10 = tr.rolling(10).mean()
    upper = hl2 + (3.0 * atr10)
    lower = hl2 - (3.0 * atr10)
    st_dir = [1] * len(df)
    for i in range(1, len(df)):
        if close.iloc[i] > upper.iloc[i - 1]:
            st_dir[i] = 1
        elif close.iloc[i] < lower.iloc[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]
    df["supertrend"] = st_dir
    return df


def get_support_resistance(df, lookback=30):
    recent = df.iloc[-(lookback + 2):-2]
    return float(recent["Low"].min()), float(recent["High"].max())


def detect_liquidity_sweep(df):
    recent = df.iloc[-17:-2]
    c = df.iloc[-2]
    swing_high = float(recent["High"].max())
    swing_low = float(recent["Low"].min())

    if float(c["High"]) > swing_high and float(c["Close"]) < swing_high:
        return "BEARISH_SWEEP"
    if float(c["Low"]) < swing_low and float(c["Close"]) > swing_low:
        return "BULLISH_SWEEP"
    return None


def detect_fvg(df):
    recent = df.iloc[-12:-1]
    for i in range(len(recent) - 2, 0, -1):
        c1, c3 = recent.iloc[i - 1], recent.iloc[i + 1]
        if float(c3["Low"]) > float(c1["High"]):
            return "BULLISH_FVG"
        if float(c3["High"]) < float(c1["Low"]):
            return "BEARISH_FVG"
    return None


def calculate_dynamic_targets(side, spot, support, resistance, atr_spot):
    """
    ATR + nearest Support/Resistance distance se realistic reversal zone
    aur option targets (T1, T2, T3) calculate karta hai.
    """
    if side == "CE":
        dist_to_zone = max(resistance - spot, atr_spot * 1.5)
        reversal_zone = round(spot + dist_to_zone, 1)
    else:
        dist_to_zone = max(spot - support, atr_spot * 1.5)
        reversal_zone = round(spot - dist_to_zone, 1)

    est_move_pts = round(dist_to_zone * APPROX_OTM_DELTA, 1)
    t1_pts = round(max(2.5, min(est_move_pts * 0.5, 5.0)), 1)
    t2_pts = round(max(5.0, min(est_move_pts * 0.8, 9.0)), 1)
    t3_pts = round(max(8.0, min(est_move_pts * 1.1, 14.0)), 1)
    return t1_pts, t2_pts, t3_pts, reversal_zone


# ================= SCANNER =================
def run_scan():
    state = load_state()
    now_ts = time.time()
    if (now_ts - state.get("last_signal_ts", 0)) < COOLDOWN_MINUTES * 60:
        print("Cooldown active. Skipping.")
        return

    df = yf.download("^NSEI", period="5d", interval="5m", progress=False)
    if df is None or len(df) < 60:
        print("Failed to fetch NIFTY data.")
        return
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = calculate_indicators(df)
    c = df.iloc[-2]  # Latest closed candle

    spot = round(float(c["Close"]), 1)
    adx = round(float(c["adx"]), 1) if not pd.isna(c["adx"]) else 15.0
    rsi = round(float(c["rsi"]), 1) if not pd.isna(c["rsi"]) else 50.0
    atr_spot = float(c["atr"]) if not pd.isna(c["atr"]) else 20.0
    ema50 = float(c["ema50"])
    macd_bull = float(c["macd"]) > float(c["macd_signal"])
    macd_bear = float(c["macd"]) < float(c["macd_signal"])
    st_bull = int(c["supertrend"]) == 1
    st_bear = int(c["supertrend"]) == -1

    support, resistance = get_support_resistance(df)
    near_support = abs(spot - support) / spot <= 0.0025
    near_resistance = abs(spot - resistance) / spot <= 0.0025

    vol_ratio = (float(c["Volume"]) / float(c["vol_ma20"])) if (not pd.isna(c["vol_ma20"]) and float(c["vol_ma20"]) > 0) else 1.0
    strong_buy_pressure = float(c["buy_pressure"]) >= 0.60
    strong_sell_pressure = float(c["sell_pressure"]) >= 0.60

    sweep = detect_liquidity_sweep(df)
    fvg = detect_fvg(df)

    # Scoring out of 10.0
    score = 0.0
    side = None
    setup_parts = []
    confirm_parts = []

    if sweep == "BULLISH_SWEEP" or near_support:
        if sweep == "BULLISH_SWEEP":
            score += 3.0
            setup_parts.append("Liquidity Sweep")
        if near_support:
            score += 1.0
            setup_parts.append("Support Bounce")
        if fvg == "BULLISH_FVG":
            score += 1.0
            setup_parts.append("FVG")
        if strong_buy_pressure:
            score += 1.0
            confirm_parts.append("Buy Pressure")
        if macd_bull:
            score += 1.5
            confirm_parts.append("MACD")
        if st_bull:
            score += 1.5
            confirm_parts.append("Supertrend")
        if spot > ema50:
            score += 1.0
            confirm_parts.append("EMA 50")
        if vol_ratio >= 1.1:
            score += 0.5
        if score >= 7.5:
            side = "CE"

    elif sweep == "BEARISH_SWEEP" or near_resistance:
        if sweep == "BEARISH_SWEEP":
            score += 3.0
            setup_parts.append("Liquidity Sweep")
        if near_resistance:
            score += 1.0
            setup_parts.append("Resistance Reject")
        if fvg == "BEARISH_FVG":
            score += 1.0
            setup_parts.append("FVG")
        if strong_sell_pressure:
            score += 1.0
            confirm_parts.append("Sell Pressure")
        if macd_bear:
            score += 1.5
            confirm_parts.append("MACD")
        if st_bear:
            score += 1.5
            confirm_parts.append("Supertrend")
        if spot < ema50:
            score += 1.0
            confirm_parts.append("EMA 50")
        if vol_ratio >= 1.1:
            score += 0.5
        if score >= 7.5:
            side = "PE"

    if not side:
        print(f"No confirmed signal. Spot: {spot} | S: {support:.1f} | R: {resistance:.1f} | Sweep: {sweep} | Score: {score:.1f}")
        return

    score = min(score, 10.0)
    expiry_dt, expiry_label, expiry_code = get_next_nifty_expiry()
    strike_sym, entry = find_low_premium_strike(spot, side, expiry_dt, expiry_code)

    # Dynamic ATR + S/R Targets
    t1_pts, t2_pts, t3_pts, reversal_zone = calculate_dynamic_targets(side, spot, support, resistance, atr_spot)
    t1 = round(entry + t1_pts, 1)
    t2 = round(entry + t2_pts, 1)
    t3 = round(entry + t3_pts, 1)
    sl = round(max(0.5, entry - SL_POINTS), 1)

    emoji = "🟢" if side == "CE" else "🔴"
    direction = "BUY CALL (CE)" if side == "CE" else "BUY PUT (PE)"
    time_str = datetime.now(IST).strftime("%d-%b-%Y %I:%M:%S %p IST")

    msg = (
        f"{emoji} JS ALGO PRO SMC ({score:.1f}/10)\n\n"
        f"📊 NIFTY: {direction}\n"
        f"📅 Expiry: {expiry_label}\n"
        f"🎯 Spot: {spot} | ADX: {adx} | RSI: {rsi}\n"
        f"🔄 Est. Reversal Zone: ~{reversal_zone} (ATR: {atr_spot:.1f})\n\n"
        f"💎 LOW PREMIUM (Rs 6 - Rs 20):\n"
        f"   📌 Strike: {strike_sym}\n"
        f"   💰 Entry: Rs {entry}\n"
        f"   ⚡ T1: Rs {t1} (+{t1_pts:.1f})\n"
        f"   ⚡ T2: Rs {t2} (+{t2_pts:.1f})\n"
        f"   ⚡ T3: Rs {t3} (+{t3_pts:.1f})\n"
        f"   🛡️ Strict SL: Rs {sl} (-{SL_POINTS:.1f} pts)\n\n"
        f"📐 Setup: {' + '.join(setup_parts)}\n"
        f"✅ Confirm: {' + '.join(confirm_parts)}\n"
        f"⏰ Time: {time_str}"
    )

    send_telegram(msg)
    state["last_signal_ts"] = now_ts
    state["last_side"] = side
    save_state(state)


if __name__ == "__main__":
    run_scan()
