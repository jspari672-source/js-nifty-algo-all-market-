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
# JS ALGO PRO OPTIONS BOT (9:15 AM - 3:30 PM IST)
# Indices: NIFTY, BANKNIFTY, SENSEX | ITM + ATM + LIVE ₹6–₹10 OTM SCANNER
# Logic: EMA 9/15 Cross OR SR Channel (10) + MACD + (Supertrend OR EMA 50) + ADX > 16.5
# ==============================================================================
API_KEY = os.getenv("ANGEL_API_KEY", "PWteqQyK").strip()
CLIENT_CODE = os.getenv("ANGEL_CLIENT_CODE", "J53344693").strip()
PIN = os.getenv("ANGEL_PIN", "1992").strip()
TOTP_SECRET = os.getenv("ANGEL_TOTP", "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

BOT_TOKEN = os.getenv("TELEGRAM_TOKEN", "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()

MIN_ADX = 16.5
COOLDOWN_SEC = 15 * 60  # Same index par 15 min cooldown

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

INDICES = {
    "NIFTY": {
        "exchange": "NSE",
        "opt_exch": "NFO",
        "spot_name": "Nifty 50",
        "token": "99926000",
        "yf_ticker": "^NSEI",
        "step": 50,
        "lot_size": 75,
        "itm_steps": 2,
    },
    "BANKNIFTY": {
        "exchange": "NSE",
        "opt_exch": "NFO",
        "spot_name": "Nifty Bank",
        "token": "99926009",
        "yf_ticker": "^NSEBANK",
        "step": 100,
        "lot_size": 30,
        "itm_steps": 2,
    },
    "SENSEX": {
        "exchange": "BSE",
        "opt_exch": "BFO",
        "spot_name": "SENSEX",
        "token": "99919000",
        "yf_ticker": "^BSESN",
        "step": 100,
        "lot_size": 20,
        "itm_steps": 2,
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


def get_candles(smartApi, meta):
    abhi = now_ist()
    try:
        res = smartApi.getCandleData({
            "exchange": meta["exchange"],
            "symboltoken": meta["token"],
            "interval": "FIVE_MINUTE",
            "fromdate": (abhi - dt.timedelta(days=4)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M"),
        })
        if res.get("status") and res.get("data"):
            df = pd.DataFrame(res["data"], columns=["Time", "Open", "High", "Low", "Close", "Volume"])
            for col in ["Open", "High", "Low", "Close"]:
                df[col] = df[col].astype(float)
            if len(df) >= 55:
                return df
    except Exception:
        pass

    # Fallback agar BSE/NSE candle API kabhi delay kare
    try:
        df = yf.download(meta["yf_ticker"], period="5d", interval="5m", progress=False)
        if df is not None and not df.empty:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df[["Open", "High", "Low", "Close"]].dropna()
            if len(df) >= 55:
                return df
    except Exception:
        pass
    return None


def check_smart_signal(smartApi, idx_name, meta):
    df = get_candles(smartApi, meta)
    if df is None or len(df) < 55:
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

    # Sideways filter: ADX > 16.5 zaroori
    if adx <= MIN_ADX:
        return None

    bull_cross = (recent_3["ema9"] <= recent_3["ema15"]).any() and (ema9 > ema15)
    bear_cross = (recent_3["ema9"] >= recent_3["ema15"]).any() and (ema9 < ema15)
    res_break = price > res_top
    sup_break = price < sup_bot

    side = None
    triggers = []
    score = 0

    # CONFIRM BUY CALL (CE)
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

    # CONFIRM BUY PUT (PE)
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
        "opt_exch": meta["opt_exch"],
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

    def get_ltp_for_strike(st_val):
        m = curr_opts[curr_opts["strike_real"] == float(st_val)]
        if m.empty:
            return f"{idx_name} {st_val} {opt_type}", None, None
        row = m.iloc[0]
        try:
            time.sleep(0.35)
            ltp = float(smartApi.ltpData(exch, row["symbol"], row["token"])["data"]["ltp"])
            return row["symbol"], row["token"], round(ltp, 1)
        except Exception:
            return row["symbol"], row["token"], None

    itm_sym, _, itm_ltp = get_ltp_for_strike(itm_strike)
    atm_sym, _, atm_ltp = get_ltp_for_strike(atm_strike)

    # ₹6 se ₹10 Low-Premium OTM Strike Scanner (1 se 16 steps OTM scan)
    otm_strikes = [atm_strike + (i * step) for i in range(1, 17)] if opt_type == "CE" else [atm_strike - (i * step) for i in range(1, 17)]
    low_pick = None
    fallback_pick = None

    for st_val in otm_strikes:
        sym, tok, ltp = get_ltp_for_strike(st_val)
        if ltp is None:
            continue
        if ltp <= 1.5:
            break
        if 5.5 <= ltp <= 10.5:
            low_pick = {"symbol": sym, "token": tok, "ltp": ltp}
            if 6.0 <= ltp <= 8.5:
                break
        elif 10.5 < ltp <= 18.0:
            fallback_pick = {"symbol": sym, "token": tok, "ltp": ltp}

    if not low_pick:
        if fallback_pick:
            low_pick = fallback_pick
        else:
            default_otm = int(atm_strike + 6 * step) if opt_type == "CE" else int(atm_strike - 6 * step)
            low_pick = {"symbol": f"{idx_name} {default_otm} {opt_type}", "token": None, "ltp": 7.0}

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

    telegram_bhejo("🟢 <b>JS Algo Pro Bot Chalu!</b> (9:15 AM – 3:30 PM | ITM + ATM + Live ₹6–₹10 OTM)")

    cooldowns = {}
    active_trade = None

    while True:
        abhi = now_ist()
        if abhi.hour > 15 or (abhi.hour == 15 and abhi.minute >= 30):
            telegram_bhejo("🛑 <b>3:30 PM IST ho gaye!</b> Market band — JS Algo aaj ke liye OFF.")
            break

        try:
            # 1. Chal rahe ₹6–₹10 trade ka live SL/Target track karein
            if active_trade and active_trade.get("token"):
                try:
                    curr_ltp = round(float(smartApi.ltpData(active_trade["exch"], active_trade["symbol"], active_trade["token"])["data"]["ltp"]), 1)
                    entry = active_trade["entry"]
                    if curr_ltp >= active_trade["t3"]:
                        telegram_bhejo(f"🏆 <b>TARGET 3 (JACKPOT) HIT! | {active_trade['symbol']}</b>\nEntry: ₹{entry} ➡️ Exit: <b>₹{curr_ltp}</b> 🔥")
                        active_trade = None
                    elif curr_ltp >= active_trade["t2"] and not active_trade.get("t2_done"):
                        active_trade["t2_done"] = True
                        active_trade["sl"] = active_trade["t1"]
                        telegram_bhejo(f"🚀 <b>TARGET 2 HIT! | {active_trade['symbol']}</b>\nCurrent: <b>₹{curr_ltp}</b> | Trailing SL ab <b>₹{active_trade['sl']}</b> par lock!")
                    elif curr_ltp >= active_trade["t1"] and not active_trade.get("t1_done"):
                        active_trade["t1_done"] = True
                        active_trade["sl"] = entry
                        telegram_bhejo(f"🎯 <b>TARGET 1 HIT! | {active_trade['symbol']}</b>\nCurrent: <b>₹{curr_ltp}</b> | 50% book karein & SL <b>Entry (₹{entry})</b> par lagayein!")
                    elif curr_ltp <= active_trade["sl"]:
                        telegram_bhejo(f"🛑 <b>SL HIT | {active_trade['symbol']}</b>\nEntry: ₹{entry} ➡️ Exit: <b>₹{curr_ltp}</b>")
                        active_trade = None
                except Exception:
                    pass

            # 2. NIFTY, BANKNIFTY aur SENSEX scan karein
            now_ts = time.time()
            for idx_name, meta in INDICES.items():
                if (now_ts - cooldowns.get(idx_name, 0)) < COOLDOWN_SEC:
                    continue

                sig = check_smart_signal(smartApi, idx_name, meta)
                if not sig:
                    continue

                cooldowns[idx_name] = now_ts
                strikes = fetch_option_strikes(smartApi, df_inst, sig)
                lot = sig["lot_size"]

                # ITM & ATM text
                itm_ltp = strikes["itm"]["ltp"]
                itm_line = f"Buy: ₹{itm_ltp} | SL: ₹{round(itm_ltp*0.88, 1)} | Tgt: ₹{round(itm_ltp*1.25, 1)}" if itm_ltp else "Live Option"

                atm_ltp = strikes["atm"]["ltp"]
                atm_line = f"Buy: ₹{atm_ltp} | SL: ₹{round(atm_ltp*0.85, 1)} | Tgt: ₹{round(atm_ltp*1.30, 1)}" if atm_ltp else "Live Option"

                # ₹6–₹10 Low-Premium OTM Levels
                low_entry = strikes["low"]["ltp"]
                low_sl = round(max(1.5, low_entry - 2.5), 1)
                low_t1 = round(low_entry + 4.0, 1)
                low_t2 = round(low_entry + 6.0, 1)
                low_t3 = round(low_entry + 9.0, 1)

                cap_1lot = int(round(low_entry * lot, 0))
                risk_1lot = int(round((low_entry - low_sl) * lot, 0))
                t1_prof = int(round((low_t1 - low_entry) * lot, 0))
                t2_prof = int(round((low_t2 - low_entry) * lot, 0))

                if strikes["low"]["token"] and active_trade is None:
                    active_trade = {
                        "symbol": strikes["low"]["symbol"],
                        "token": strikes["low"]["token"],
                        "exch": sig["opt_exch"],
                        "entry": low_entry,
                        "sl": low_sl,
                        "t1": low_t1,
                        "t2": low_t2,
                        "t3": low_t3,
                        "t1_done": False,
                        "t2_done": False,
                    }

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

        time.sleep(30)


if __name__ == "__main__":
    main()
