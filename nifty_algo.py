import os
import sys
import subprocess
import time
import datetime as dt

# Auto-install packages (Colab aur GitHub dono mein chalega)
for pkg in ["smartapi-python", "pyotp", "logzero", "websocket-client", "pandas", "numpy", "requests"]:
    try:
        mod = "SmartApi" if pkg == "smartapi-python" else ("websocket" if pkg == "websocket-client" else pkg)
        __import__(mod)
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", pkg])

import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

# ==============================================================================
# YOUR EXACT ANGEL ONE & TELEGRAM DETAILS
# ==============================================================================
API_KEY = "PWteqQyK"
CLIENT_CODE = "J53344693"
PIN = "1992"
TOTP_SECRET = "ZU4PXBTL546UV3AKOJSOK2PPTY"

BOT_TOKEN = "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A"
CHAT_ID = "8614440597"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

INDICES = {
    "NIFTY": {"exch": "NSE", "opt_exch": "NFO", "token": "99926000", "name": "Nifty 50", "step": 50, "lot": 75},
    "BANKNIFTY": {"exch": "NSE", "opt_exch": "NFO", "token": "99926009", "name": "Nifty Bank", "step": 100, "lot": 30},
    "SENSEX": {"exch": "BSE", "opt_exch": "BFO", "token": "99919000", "name": "SENSEX", "step": 100, "lot": 20},
}


def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None)


def telegram_bhejo(message):
    print(f"[{now_ist():%I:%M:%S %p}] {message}\n")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=10)
    except Exception as e:
        print("Telegram Error:", e)


def calc_indicators(df):
    for col in ["Open", "High", "Low", "Close"]:
        df[col] = df[col].astype(float)

    c, h, l = df["Close"], df["High"], df["Low"]
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd_hist"] = (ema12 - ema26) - (ema12 - ema26).ewm(span=9, adjust=False).mean()

    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1/14, adjust=False).mean()
    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pdi = 100 * pd.Series(pdm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / atr14.replace(0, 1e-9)
    mdi = 100 * pd.Series(mdm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / atr14.replace(0, 1e-9)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, 1e-9)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()

    # Fixed Supertrend (10, 3)
    atr10 = tr.ewm(alpha=1/10, adjust=False).mean()
    hl2 = (h + l) / 2.0
    ub = (hl2 + 3.0 * atr10).values.copy()
    lb = (hl2 - 3.0 * atr10).values.copy()
    cv = c.values
    st = np.ones(len(df), dtype=int)
    for i in range(1, len(df)):
        if cv[i - 1] > lb[i - 1]:
            lb[i] = max(lb[i], lb[i - 1])
        if cv[i - 1] < ub[i - 1]:
            ub[i] = min(ub[i], ub[i - 1])
        if cv[i] > ub[i - 1]:
            st[i] = 1
        elif cv[i] < lb[i - 1]:
            st[i] = -1
        else:
            st[i] = st[i - 1]
    df["supertrend"] = st
    return df


# ==============================================================================
# 1. ANGEL ONE LOGIN
# ==============================================================================
smartApi = SmartConnect(api_key=API_KEY)
totp = pyotp.TOTP(TOTP_SECRET).now()
data = smartApi.generateSession(CLIENT_CODE, PIN, totp)

if data.get("status"):
    print("✅ Login Successful! Badhai ho!")
    balance = smartApi.rmsLimit()
    print("💰 Aapka Available Cash:", balance["data"]["availablecash"])
else:
    print("❌ Login Fail:", data.get("message"))
    sys.exit()

# ==============================================================================
# 2. OPTION CHAIN LOAD (NIFTY, BANKNIFTY & SENSEX)
# ==============================================================================
print("⏳ Option data load ho raha hai...")
instruments = requests.get(
    "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json",
    timeout=30,
).json()
df_inst = pd.DataFrame(instruments)
today_ist = pd.Timestamp(now_ist().date())

opts_by_index = {}
for idx_name in INDICES:
    sub = df_inst[(df_inst["name"] == idx_name) & (df_inst["instrumenttype"] == "OPTIDX")].copy()
    sub["expiry_dt"] = pd.to_datetime(sub["expiry"], format="%d%b%Y", errors="coerce")
    near_exp = sub[sub["expiry_dt"] >= today_ist]["expiry_dt"].min()
    cur = sub[sub["expiry_dt"] == near_exp].copy()
    cur["strike_real"] = cur["strike"].astype(float) / 100.0
    opts_by_index[idx_name] = cur

# ==============================================================================
# 3. 9:30 AM IST START WAIT + START ALERT
# ==============================================================================
while True:
    abhi = now_ist()
    if abhi.hour < 9 or (abhi.hour == 9 and abhi.minute < 30):
        print(f"⏳ {abhi:%I:%M:%S %p} — 9:30 AM IST ka intezaar ho raha hai...")
        time.sleep(10)
    else:
        break

if now_ist().hour > 15 or (now_ist().hour == 15 and now_ist().minute >= 30):
    telegram_bhejo("🛑 3:30 PM IST ho gaye! Market band — JS Algo aaj ke liye band.")
    sys.exit()

print("🤖 JS Algo Full Signal Bot Chalu Ho Gaya (9:30 AM - 3:30 PM IST chalega)...\n")
telegram_bhejo(
    "🟢 JS Algo Full Signal Bot ON Ho Gaya! (9:30 AM - 3:30 PM IST)\n"
    "🔍 Abhi Nifty, BankNifty & Sensex scan shuru — confirm signal milte hi turant bhejunga aur har 30 min mein update dunga!"
)

last_signal = {}
active_low_trades = {}
total_signals_today = 0
last_30min_check = time.time()

# ==============================================================================
# 4. LIVE SCANNER LOOP (9:30 AM SE 3:30 PM IST)
# ==============================================================================
while True:
    abhi = now_ist()

    # 3:30 PM IST par band hone se pehle confirm message bhej kar band hoga
    if abhi.hour > 15 or (abhi.hour == 15 and abhi.minute >= 30):
        telegram_bhejo(
            f"🛑 3:30 PM IST Ho Gaye! Market Band — JS Algo Aaj Ke Liye OFF.\n"
            f"📊 Aaj Total Confirm Signals Bheje: {total_signals_today}"
        )
        break

    # Har 30 minute mein Bot Active Update bhejega
    if (time.time() - last_30min_check) >= 30 * 60:
        last_30min_check = time.time()
        telegram_bhejo(
            f"⏱️ 30-Min Bot Status ({abhi:%I:%M %p} IST): JS Algo ON & Live Scan Chalu Hai!\n"
            f"✅ Aaj Ab Tak Confirm Signals: {total_signals_today} (3:30 PM tak active rahega)"
        )

    # --------------------------------------------------------------------------
    # STEP A: CHAL RAHE ₹6-₹10 LOW-PREMIUM TRADES KO LIVE TRACK KARNA
    # --------------------------------------------------------------------------
    for idx_name in list(active_low_trades.keys()):
        trd = active_low_trades[idx_name]
        try:
            time.sleep(1.0)
            ltp_d = smartApi.ltpData(trd["exch"], trd["symbol"], trd["token"])
            if ltp_d and ltp_d.get("status"):
                live_p = round(float(ltp_d["data"]["ltp"]), 1)
                ent = trd["entry"]
                if live_p >= trd["t3"]:
                    telegram_bhejo(f"🏆 TARGET 3 (JACKPOT) HIT! | {trd['symbol']}\nEntry: ₹{ent} ➡️ Live: ₹{live_p} (+{round(live_p-ent,1)} pts) 🔥")
                    del active_low_trades[idx_name]
                elif live_p >= trd["t2"] and not trd["t2_hit"]:
                    trd["t2_hit"] = True
                    trd["sl"] = trd["t1"]
                    telegram_bhejo(f"🚀 TARGET 2 HIT! | {trd['symbol']}\nEntry: ₹{ent} ➡️ Live: ₹{live_p} | SL ab ₹{trd['sl']} par lock!")
                elif live_p >= trd["t1"] and not trd["t1_hit"]:
                    trd["t1_hit"] = True
                    trd["sl"] = ent
                    telegram_bhejo(f"🎯 TARGET 1 HIT! | {trd['symbol']}\nEntry: ₹{ent} ➡️ Live: ₹{live_p} (+{round(live_p-ent,1)} pts) | 50% book karein & SL Entry (₹{ent}) par lagayein!")
                elif live_p <= trd["sl"]:
                    telegram_bhejo(f"🛑 ANTI-HUNT SL HIT | {trd['symbol']}\nEntry: ₹{ent} ➡️ Exit: ₹{live_p}")
                    del active_low_trades[idx_name]
        except Exception:
            pass

    # --------------------------------------------------------------------------
    # STEP B: NAYA CONFIRM SIGNAL SCAN KARNA (NIFTY, BANKNIFTY & SENSEX)
    # --------------------------------------------------------------------------
    for idx_name, meta in INDICES.items():
        try:
            ltp_res = smartApi.ltpData(meta["exch"], meta["name"], meta["token"])
            time.sleep(1.2)
            if not (ltp_res and ltp_res.get("status")):
                continue
            spot_ltp = float(ltp_res["data"]["ltp"])

            to_date = abhi.strftime("%Y-%m-%d %H:%M")
            from_date = (abhi - dt.timedelta(days=4)).strftime("%Y-%m-%d 09:15")
            res = smartApi.getCandleData({
                "exchange": meta["exch"],
                "symboltoken": meta["token"],
                "interval": "FIVE_MINUTE",
                "fromdate": from_date,
                "todate": to_date,
            })
            time.sleep(1.2)

            if not (res and res.get("status") and res.get("data") and len(res["data"]) >= 55):
                continue

            df = pd.DataFrame(res["data"], columns=["Time", "Open", "High", "Low", "Close", "Volume"])
            df = calc_indicators(df)

            curr = df.iloc[-1]
            recent_3 = df.iloc[-4:]
            sr_zone = df.iloc[-11:-1]  # SR Channel (10)

            ema9 = round(float(curr["ema9"]), 2)
            ema15 = round(float(curr["ema15"]), 2)
            ema50 = round(float(curr["ema50"]), 2)
            macd_h = float(curr["macd_hist"])
            adx = round(float(curr["adx"]), 1)
            st = int(curr["supertrend"])

            # Sideways market block: ADX > 16.5 zaroori
            if adx <= 16.5:
                continue

            bull_cross = (recent_3["ema9"] <= recent_3["ema15"]).any() and (ema9 > ema15)
            bear_cross = (recent_3["ema9"] >= recent_3["ema15"]).any() and (ema9 < ema15)
            res_break = spot_ltp > float(sr_zone["High"].max())
            sup_break = spot_ltp < float(sr_zone["Low"].min())

            current_signal = None
            reason = ""
            if (ema9 > ema15) and (bull_cross or res_break) and (macd_h > 0) and ((st == 1) or (spot_ltp > ema50)):
                current_signal = "BUY CALL"
                reason = "SR Channel Breakout + MACD" if res_break else "EMA 9/15 Cross + MACD"
            elif (ema9 < ema15) and (bear_cross or sup_break) and (macd_h < 0) and ((st == -1) or (spot_ltp < ema50)):
                current_signal = "BUY PUT"
                reason = "SR Channel Breakdown + MACD" if sup_break else "EMA 9/15 Cross + MACD"

            if not current_signal:
                continue

            sig_id = f"{current_signal}_{curr['Time']}"
            if last_signal.get(idx_name) == sig_id:
                continue

            opt_type = "CE" if current_signal == "BUY CALL" else "PE"
            step = meta["step"]
            atm_strike = int(round(spot_ltp / step) * step)
            itm_strike = atm_strike - (2 * step) if opt_type == "CE" else atm_strike + (2 * step)

            cur_opts = opts_by_index[idx_name]
            cur_opts = cur_opts[cur_opts["symbol"].str.endswith(opt_type)]

            def get_opt(st_val):
                m = cur_opts[cur_opts["strike_real"] == float(st_val)]
                if m.empty:
                    return f"{idx_name} {st_val} {opt_type}", None, None
                row = m.iloc[0]
                try:
                    time.sleep(1.1)
                    d = smartApi.ltpData(meta["opt_exch"], row["symbol"], row["token"])
                    if d and d.get("status"):
                        return row["symbol"], row["token"], round(float(d["data"]["ltp"]), 1)
                except Exception:
                    pass
                return row["symbol"], row["token"], None

            itm_sym, _, itm_ltp = get_opt(itm_strike)
            atm_sym, _, atm_ltp = get_opt(atm_strike)

            # Exact ₹6, ₹8, ₹10 Low-Premium Strike Finder (₹5.5 se ₹10.5 zone)
            otm_list = [atm_strike + i * step for i in range(4, 12)] if opt_type == "CE" else [atm_strike - i * step for i in range(4, 12)]
            low_sym, low_tok, low_ltp = f"{idx_name} {otm_list[2]} {opt_type}", None, 6.0
            for st_val in otm_list:
                s_name, s_tok, s_ltp = get_opt(st_val)
                if s_ltp is not None and 5.5 <= s_ltp <= 10.5:
                    low_sym, low_tok, low_ltp = s_name, s_tok, s_ltp
                    if 6.0 <= s_ltp <= 8.5:
                        break

            itm_txt = f"₹{itm_ltp} (SL ₹{round(itm_ltp*0.85,1)} | Tgt ₹{round(itm_ltp*1.30,1)})" if itm_ltp else "Live"
            atm_txt = f"₹{atm_ltp} (SL ₹{round(atm_ltp*0.85,1)} | Tgt ₹{round(atm_ltp*1.30,1)})" if atm_ltp else "Live"

            low_sl = round(max(1.5, low_ltp - 2.5), 1)
            low_t1 = round(max(10.0, low_ltp + 4.0), 1)
            low_t2 = round(low_t1 + 2.0, 1)
            low_t3 = round(low_t1 + 5.0, 1)

            if low_tok:
                active_low_trades[idx_name] = {
                    "symbol": low_sym,
                    "token": low_tok,
                    "exch": meta["opt_exch"],
                    "entry": low_ltp,
                    "sl": low_sl,
                    "t1": low_t1,
                    "t2": low_t2,
                    "t3": low_t3,
                    "t1_hit": False,
                    "t2_hit": False,
                }

            msg = (
                f"🔔 JS ALGO CONFIRM SIGNAL ({idx_name})\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚡ Signal: {current_signal} ({reason})\n"
                f"📊 {idx_name} Spot: {spot_ltp} | ADX: {adx}\n"
                f"📈 EMA9: {ema9} | EMA15: {ema15} | EMA50: {ema50}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🛡️ 1) ITM (High Premium): {itm_sym}\n"
                f"   Buy: {itm_txt}\n"
                f"💎 2) ATM (Medium Premium): {atm_sym}\n"
                f"   Buy: {atm_txt}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔥 3) OTM LOW PREMIUM (₹6-₹10 — LIVE TRACKED):\n"
                f"📌 Option: {low_sym}\n"
                f"🟢 LIVE BUY ENTRY: ₹{low_ltp} (Move Potential: ₹{low_ltp} ➡️ ₹{low_t1}+)\n"
                f"🛑 Anti-Hunt SL: ₹{low_sl} (-2.5 pts)\n"
                f"🎯 Target 1: ₹{low_t1} (Confirm Target)\n"
                f"🎯 Target 2: ₹{low_t2} 🚀\n"
                f"🏆 Target 3: ₹{low_t3} 🔥\n"
                f"💰 1 Lot ({meta['lot']} Qty) Capital: ~₹{int(low_ltp*meta['lot'])} | Max Risk: ~₹{int((low_ltp-low_sl)*meta['lot'])}"
            )
            telegram_bhejo(msg)
            last_signal[idx_name] = sig_id
            total_signals_today += 1

        except Exception as e:
            print(f"⚠️ {idx_name} Dobara try kar rahe hain... ({e})")
            time.sleep(3)

    time.sleep(25)
