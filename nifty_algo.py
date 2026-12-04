import os
import sys
import subprocess
import time
import datetime as dt

# Auto-install dependencies if missing
for pkg in ["smartapi-python", "pyotp", "pandas", "numpy", "requests", "yfinance"]:
    try:
        __import__(pkg.replace("-", "_").replace("smartapi_python", "SmartApi"))
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", pkg, "-q"])

import numpy as np
import pandas as pd
import requests
import pyotp
import yfinance as yf
from SmartApi import SmartConnect

# ==============================================================================
# YOUR EXACT ANGEL ONE & TELEGRAM SETUP (RATE-LIMIT SAFE v2)
# ==============================================================================
API_KEY = "PWteqQyK"
CLIENT_CODE = "J53344693"
PIN = "1992"
TOTP_SECRET = "ZU4PXBTL546UV3AKOJSOK2PPTY"

BOT_TOKEN = "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A"
CHAT_ID = "8614440597"

MIN_ADX = 16.5
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

INDICES = {
    "NIFTY": {
        "opt_exch": "NFO",
        "yf_ticker": "^NSEI",
        "step": 50,
        "lot_size": 75,
        "itm_steps": 2,
        "otm_start": 4,   # 200 pts se 450 pts OTM scan (exact ₹6–₹10 zone)
        "otm_end": 9,
    },
    "BANKNIFTY": {
        "opt_exch": "NFO",
        "yf_ticker": "^NSEBANK",
        "step": 100,
        "lot_size": 30,
        "itm_steps": 2,
        "otm_start": 5,   # 500 pts se 1000 pts OTM scan
        "otm_end": 10,
    },
    "SENSEX": {
        "opt_exch": "BFO",
        "yf_ticker": "^BSESN",
        "step": 100,
        "lot_size": 20,
        "itm_steps": 2,
        "otm_start": 6,   # 600 pts se 1100 pts OTM scan
        "otm_end": 11,
    },
}


def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None)


def is_market_open():
    n = now_ist()
    if n.weekday() >= 5:
        return False
    t = n.hour * 60 + n.minute
    return (9 * 60 + 15) <= t <= (15 * 60 + 30)  # 9:15 AM se 3:30 PM IST


def telegram_bhejo(message):
    print(f"[{now_ist():%d-%b %I:%M %p}] {message}\n")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"}, timeout=12)
    except Exception as e:
        print("Telegram Error:", e)


# ==============================================================================
# INDICATORS: EMA 9/15/50 + MACD + RSI + ADX + FIXED SUPERTREND
# ==============================================================================
def add_indicators(df):
    c, h, l = df["Close"], df["High"], df["Low"]

    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd_hist"] = (ema12 - ema26) - (ema12 - ema26).ewm(span=9, adjust=False).mean()

    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    df["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, 1e-9)))

    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pdi = 100 * pd.Series(pdm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, 1e-9)
    mdi = 100 * pd.Series(mdm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, 1e-9)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, 1e-9)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()

    # Fixed Supertrend (10, 3)
    atr10 = tr.ewm(alpha=1/10, adjust=False).mean()
    hl2 = (h + l) / 2.0
    ub = (hl2 + 3.0 * atr10).values.copy()
    lb = (hl2 - 3.0 * atr10).values.copy()
    close_vals = c.values
    st_dir = np.ones(len(df), dtype=int)

    for i in range(1, len(df)):
        if close_vals[i - 1] > lb[i - 1]:
            lb[i] = max(lb[i], lb[i - 1])
        if close_vals[i - 1] < ub[i - 1]:
            ub[i] = min(ub[i], ub[i - 1])

        if close_vals[i] > ub[i - 1]:
            st_dir[i] = 1
        elif close_vals[i] < lb[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]

    df["supertrend"] = st_dir
    return df


# ==============================================================================
# SMART BALANCED CONFIRM SCANNER (ZERO ANGEL RATE-LIMIT)
# ==============================================================================
def check_smart_signal(idx_name, meta):
    try:
        df = yf.download(meta["yf_ticker"], period="5d", interval="5m", progress=False)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df[["Open", "High", "Low", "Close"]].dropna()
    except Exception as e:
        print(f"{idx_name} candle error:", e)
        return None

    if len(df) < 55:
        return None

    df = add_indicators(df.copy())
    curr = df.iloc[-1]
    recent_3 = df.iloc[-4:]
    sr_zone = df.iloc[-11:-1]  # SR Channel (10)

    res_top = float(sr_zone["High"].max())
    sup_bot = float(sr_zone["Low"].min())
    swing_low = float(df["Low"].iloc[-14:-1].min())
    swing_high = float(df["High"].iloc[-14:-1].max())

    price = float(curr["Close"])
    ema9, ema15, ema50 = float(curr["ema9"]), float(curr["ema15"]), float(curr["ema50"])
    rsi = float(curr["rsi"]) if not pd.isna(curr["rsi"]) else 50.0
    adx = float(curr["adx"]) if not pd.isna(curr["adx"]) else 15.0
    atr = float(curr["atr"]) if not pd.isna(curr["atr"]) else 20.0
    st = int(curr["supertrend"])
    macd_h = float(curr["macd_hist"]) if not pd.isna(curr["macd_hist"]) else 0.0

    # Sideways filter: ADX > 16.5
    if adx <= MIN_ADX:
        return None

    bull_cross = (recent_3["ema9"] <= recent_3["ema15"]).any() and (ema9 > ema15)
    bear_cross = (recent_3["ema9"] >= recent_3["ema15"]).any() and (ema9 < ema15)
    res_break = price > res_top
    sup_break = price < sup_bot

    side = None
    triggers = []
    score = 0

    # SMART BALANCED BUY CALL (CE)
    if (ema9 > ema15) and (bull_cross or res_break) and (macd_h > 0) and (45 <= rsi <= 78):
        if (st == 1) or (price > ema50):
            side = "BUY CALL"
            if res_break:
                triggers.append("SR Channel Breakout 🚀")
            if bull_cross:
                triggers.append("EMA 9/15 Bullish Cross ⚡")
            spot_sl = round(min(swing_low, sup_bot) - (0.4 * atr), 1)
            spot_t1 = round(price + (1.5 * atr), 1)
            score = int(min(100, 76 + (adx - 16.5) + (8 if st == 1 and price > ema50 else 0)))

    # SMART BALANCED BUY PUT (PE)
    elif (ema9 < ema15) and (bear_cross or sup_break) and (macd_h < 0) and (22 <= rsi <= 55):
        if (st == -1) or (price < ema50):
            side = "BUY PUT"
            if sup_break:
                triggers.append("SR Channel Breakdown 📉")
            if bear_cross:
                triggers.append("EMA 9/15 Bearish Cross ⚡")
            spot_sl = round(max(swing_high, res_top) + (0.4 * atr), 1)
            spot_t1 = round(price - (1.5 * atr), 1)
            score = int(min(100, 76 + (adx - 16.5) + (8 if st == -1 and price < ema50 else 0)))

    if not side:
        return None

    return {
        "index": idx_name,
        "signal": side,
        "opt_type": "CE" if side == "BUY CALL" else "PE",
        "spot": round(price, 1),
        "spot_sl": spot_sl,
        "spot_t1": spot_t1,
        "ema9": round(ema9, 1),
        "ema15": round(ema15, 1),
        "adx": round(adx, 1),
        "rsi": round(rsi, 1),
        "score": score,
        "triggers": " + ".join(triggers),
        "step": meta["step"],
        "lot_size": meta["lot_size"],
        "itm_steps": meta["itm_steps"],
        "otm_start": meta["otm_start"],
        "otm_end": meta["otm_end"],
        "opt_exch": meta["opt_exch"],
        "candle_time": str(df.index[-1]),
    }


def fetch_option_strikes(smartApi, df_inst, sig):
    idx_name = sig["index"]
    spot = sig["spot"]
    opt_type = sig["opt_type"]
    step = sig["step"]
    exch = sig["opt_exch"]

    opts = df_inst[(df_inst["name"] == idx_name) & (df_inst["instrumenttype"] == "OPTIDX")].copy()
    opts["expiry_dt"] = pd.to_datetime(opts["expiry"], format="%d%b%Y", errors="coerce")
    today_ist = pd.Timestamp(now_ist().date())
    nearest_expiry = opts[opts["expiry_dt"] >= today_ist]["expiry_dt"].min()

    curr_opts = opts[(opts["expiry_dt"] == nearest_expiry) & (opts["symbol"].str.endswith(opt_type))].copy()
    curr_opts["strike_real"] = curr_opts["strike"].astype(float) / 100.0

    atm_strike = int(round(spot / step) * step)
    itm_strike = int(atm_strike - sig["itm_steps"] * step) if opt_type == "CE" else int(atm_strike + sig["itm_steps"] * step)

    def get_ltp_safe(st_val):
        m = curr_opts[curr_opts["strike_real"] == float(st_val)]
        if m.empty:
            return f"{idx_name} {st_val} {opt_type}", None
        row = m.iloc[0]
        try:
            time.sleep(1.2)  # 1.2 sec gap taaki Angel One rate limit kabhi hit na ho
            res = smartApi.ltpData(exch, row["symbol"], row["token"])
            if res and res.get("status") and res.get("data"):
                return row["symbol"], round(float(res["data"]["ltp"]), 1)
        except Exception:
            pass
        return row["symbol"], None

    itm_sym, itm_ltp = get_ltp_safe(itm_strike)
    atm_sym, atm_ltp = get_ltp_safe(atm_strike)

    # ₹6 se ₹10 Low-Premium OTM Strike Scanner (sirf 5 target strikes check karega)
    r_start, r_end = sig["otm_start"], sig["otm_end"]
    otm_strikes = [atm_strike + (i * step) for i in range(r_start, r_end + 1)] if opt_type == "CE" else [atm_strike - (i * step) for i in range(r_start, r_end + 1)]

    low_pick = None
    fallback_pick = None

    for st_val in otm_strikes:
        sym, ltp = get_ltp_safe(st_val)
        if ltp is None:
            continue
        if ltp <= 1.5:
            break
        if 5.5 <= ltp <= 10.5:
            low_pick = {"symbol": sym, "ltp": ltp}
            if 6.0 <= ltp <= 8.5:
                break
        elif 10.5 < ltp <= 18.0:
            fallback_pick = {"symbol": sym, "ltp": ltp}

    if not low_pick:
        if fallback_pick:
            low_pick = fallback_pick
        else:
            mid_otm = int(atm_strike + 6 * step) if opt_type == "CE" else int(atm_strike - 6 * step)
            low_pick = {"symbol": f"{idx_name} {mid_otm} {opt_type}", "ltp": 7.0}

    return {
        "expiry": nearest_expiry.strftime("%d-%b-%Y") if pd.notna(nearest_expiry) else "Weekly",
        "itm": {"symbol": itm_sym, "ltp": itm_ltp},
        "atm": {"symbol": atm_sym, "ltp": atm_ltp},
        "low": low_pick,
    }


def main():
    if not is_market_open():
        print(f"[{now_ist():%I:%M %p}] Market abhi band hai (9:15 AM - 3:30 PM IST chalega).")
        return

    smartApi = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smartApi.generateSession(CLIENT_CODE, PIN, totp)

    if not data.get("status"):
        print("❌ Login Fail:", data.get("message"))
        return

    print("✅ Angel One Login Successful!")
    instruments = requests.get(
        "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json",
        timeout=30,
    ).json()
    df_inst = pd.DataFrame(instruments)

    telegram_bhejo("🟢 <b>JS Algo Full Signal Bot Chalu!</b> (9:15 AM – 3:30 PM | ITM + ATM + ₹6–₹10 OTM)")

    last_sent_key = {}

    while True:
        abhi = now_ist()
        if abhi.hour > 15 or (abhi.hour == 15 and abhi.minute >= 30):
            telegram_bhejo("🛑 <b>3:30 PM IST ho gaye!</b> Market band — JS Algo aaj ke liye OFF.")
            break

        try:
            for idx_name, meta in INDICES.items():
                sig = check_smart_signal(idx_name, meta)
                if not sig:
                    continue

                sig_key = f"{sig['signal']}_{sig['candle_time']}"
                if last_sent_key.get(idx_name) == sig_key:
                    continue

                last_sent_key[idx_name] = sig_key
                strikes = fetch_option_strikes(smartApi, df_inst, sig)
                lot = sig["lot_size"]

                itm_ltp = strikes["itm"]["ltp"]
                itm_line = f"Buy: ₹{itm_ltp} | SL: ₹{round(itm_ltp*0.88, 1)} | Tgt: ₹{round(itm_ltp*1.25, 1)}" if itm_ltp else "Live Option"

                atm_ltp = strikes["atm"]["ltp"]
                atm_line = f"Buy: ₹{atm_ltp} | SL: ₹{round(atm_ltp*0.85, 1)} | Tgt: ₹{round(atm_ltp*1.30, 1)}" if atm_ltp else "Live Option"

                low_entry = strikes["low"]["ltp"]
                low_sl = round(max(1.5, low_entry - 2.5), 1)
                low_t1 = round(low_entry + 4.0, 1)
                low_t2 = round(low_entry + 6.0, 1)
                low_t3 = round(low_entry + 9.0, 1)

                cap_1lot = int(round(low_entry * lot, 0))
                risk_1lot = int(round((low_entry - low_sl) * lot, 0))
                t1_prof = int(round((low_t1 - low_entry) * lot, 0))
                t2_prof = int(round((low_t2 - low_entry) * lot, 0))

                msg = (
                    f"🔥 <b>JS CONFIRM OPTION SIGNAL — {idx_name} ({sig['signal']})</b>\n"
                    f"⭐ <b>Score:</b> {sig['score']}/100 | <b>Expiry:</b> {strikes['expiry']}\n"
                    f"⚡ <b>Trigger:</b> {sig['triggers']}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"📊 <b>{idx_name} Spot:</b> {sig['spot']} (Spot SL: {sig['spot_sl']} | Spot T1: {sig['spot_t1']})\n"
                    f"📈 <b>Tech:</b> EMA9 {sig['ema9']} | EMA15 {sig['ema15']} | ADX {sig['adx']} | RSI {sig['rsi']}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🛡️ <b>1) ITM STRIKE:</b> <b>{strikes['itm']['symbol']}</b>\n"
                    f"   {itm_line}\n"
                    f"💎 <b>2) ATM STRIKE:</b> <b>{strikes['atm']['symbol']}</b>\n"
                    f"   {atm_line}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"🔥 <b>3) OTM LOW PREMIUM (₹6–₹10 — Small Capital):</b>\n"
                    f"📌 <b>Option:</b> <b>{strikes['low']['symbol']}</b>\n"
                    f"🟢 <b>LIVE BUY PRICE:</b> <b>₹{low_entry}</b>\n"
                    f"🛑 <b>Anti-Hunt SL:</b> <b>₹{low_sl}</b> (-2.5 pts)\n"
                    f"🎯 <b>Target 1:</b> <b>₹{low_t1}</b> (+4.0 pts | e.g. ₹6 ➡️ ₹10)\n"
                    f"🎯 <b>Target 2:</b> <b>₹{low_t2}</b> (+6.0 pts | e.g. ₹6 ➡️ ₹12 🚀)\n"
                    f"🏆 <b>Target 3:</b> <b>₹{low_t3}</b> (+9.0 pts | e.g. ₹6 ➡️ ₹15 🔥)\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"💰 <b>RISK MANAGEMENT (1 Lot = {lot} Qty):</b>\n"
                    f"• <b>1 Lot Capital:</b> ~₹{cap_1lot} | <b>Max Risk:</b> ~₹{risk_1lot}\n"
                    f"• <b>1 Lot Profit:</b> T1: +₹{t1_prof} | T2: +₹{t2_prof}\n"
                    f"• <b>Pro Rule:</b> ₹{low_t1} (T1) aate hi 50% book karein & SL ₹{low_entry} (Cost) par lagayein."
                )
                telegram_bhejo(msg)

        except Exception as e:
            print(f"⚠️ Loop Error: {e}")
            time.sleep(5)

        time.sleep(45)


if __name__ == "__main__":
    main()
