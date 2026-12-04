import time
import datetime as dt
import requests
import pandas as pd
import numpy as np
import pyotp
from SmartApi import SmartConnect

API_KEY = "PWteqQyK"
CLIENT_CODE = "J53344693"
PIN = "1992"
TOTP_SECRET = "ZU4PXBTL546UV3AKOJSOK2PPTY"

BOT_TOKEN = "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A"
CHAT_ID = "8614440597"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None)

def is_market_live(abhi):
    # Monday=0 to Friday=4, 9:15 AM se 3:30 PM IST tak live
    if abhi.weekday() >= 5:
        return False
    start = abhi.replace(hour=9, minute=15, second=0, microsecond=0)
    end = abhi.replace(hour=15, minute=30, second=0, microsecond=0)
    return start <= abhi <= end

def telegram_bhejo(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=10)
    except Exception as e:
        print("Telegram Error:", e)

def calculate_indicators(df):
    # EMA 9, 15, 50
    df['ema9'] = df['Close'].ewm(span=9, adjust=False).mean()
    df['ema15'] = df['Close'].ewm(span=15, adjust=False).mean()
    df['ema50'] = df['Close'].ewm(span=50, adjust=False).mean()

    # SR Channel (10)
    df['res10'] = df['High'].rolling(10).max().shift(1)
    df['sup10'] = df['Low'].rolling(10).min().shift(1)

    # MACD Momentum (12, 26, 9)
    exp1 = df['Close'].ewm(span=12, adjust=False).mean()
    exp2 = df['Close'].ewm(span=26, adjust=False).mean()
    df['macd'] = exp1 - exp2
    df['macd_signal'] = df['macd'].ewm(span=9, adjust=False).mean()

    # Fixed Supertrend (Period 10, Multiplier 3) + ADX (14)
    tr1 = df['High'] - df['Low']
    tr2 = (df['High'] - df['Close'].shift(1)).abs()
    tr3 = (df['Low'] - df['Close'].shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/14, adjust=False).mean()

    hl2 = (df['High'] + df['Low']) / 2
    atr10 = tr.rolling(10).mean()
    upperband = hl2 + (3 * atr10)
    lowerband = hl2 - (3 * atr10)
    st_dir = [1] * len(df)
    for i in range(1, len(df)):
        if df['Close'].iloc[i] > upperband.iloc[i - 1]:
            st_dir[i] = 1
        elif df['Close'].iloc[i] < lowerband.iloc[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]
    df['st_dir'] = st_dir

    high_diff = df['High'].diff()
    low_diff = -df['Low'].diff()
    plus_dm = np.where((high_diff > low_diff) & (high_diff > 0), high_diff, 0.0)
    minus_dm = np.where((low_diff > high_diff) & (low_diff > 0), low_diff, 0.0)
    plus_di = 100 * (pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / atr)
    minus_di = 100 * (pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / atr)
    dx = (abs(plus_di - minus_di) / (plus_di + minus_di)) * 100
    df['adx'] = dx.ewm(alpha=1/14, adjust=False).mean()
    return df

def find_low_premium_strike(smartApi, current_opts, nifty_ltp, opt_type):
    atm_strike = round(nifty_ltp / 50) * 50
    offsets = range(200, 1200, 50) if opt_type == "CE" else range(-200, -1200, -50)
    best_opt = None
    best_diff = 999

    for off in offsets:
        strike_val = float((atm_strike + off) * 100)
        match = current_opts[
            (current_opts['strike'].astype(float) == strike_val) &
            (current_opts['symbol'].str.endswith(opt_type))
        ]
        if not match.empty:
            sym = match.iloc[0]['symbol']
            tok = match.iloc[0]['token']
            try:
                time.sleep(0.35)
                ltp = smartApi.ltpData("NFO", sym, tok)['data']['ltp']
                if 6.0 <= ltp <= 10.0:
                    if abs(ltp - 7.5) < best_diff:
                        best_diff = abs(ltp - 7.5)
                        best_opt = (sym, ltp)
                elif ltp < 5.5:
                    break
            except Exception:
                continue
    return best_opt

smartApi = SmartConnect(api_key=API_KEY)
totp = pyotp.TOTP(TOTP_SECRET).now()
data = smartApi.generateSession(CLIENT_CODE, PIN, totp)

if data.get('status'):
    print("✅ Angel One Login Successful!")
else:
    print("❌ Login Fail:", data.get('message'))
    exit()

instruments = requests.get(
    "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json",
    timeout=30
).json()

df_inst = pd.DataFrame(instruments)
nifty_opts = df_inst[(df_inst['name'] == 'NIFTY') & (df_inst['instrumenttype'] == 'OPTIDX')].copy()
nifty_opts['expiry_dt'] = pd.to_datetime(nifty_opts['expiry'], format='%d%b%Y', errors='coerce')

today_ist = pd.Timestamp(now_ist().date())
nearest_expiry = nifty_opts[nifty_opts['expiry_dt'] >= today_ist]['expiry_dt'].min()
current_opts = nifty_opts[nifty_opts['expiry_dt'] == nearest_expiry]

telegram_bhejo("🟢 JS Algo Smart Confirm Bot Chalu! (9:15 AM - 3:30 PM Active | ₹6–₹10 Zone)")
last_signal = None
close_notified_date = None

while True:
    abhi = now_ist()
    live_mode = is_market_live(abhi)

    if not live_mode and abhi.weekday() < 5 and abhi.hour == 15 and abhi.minute >= 30:
        if close_notified_date != abhi.date():
            telegram_bhejo("🛑 3:30 PM IST! Market band — ab sirf confirm signal watch mode chalu hai.")
            close_notified_date = abhi.date()
            last_signal = None

    try:
        nifty_ltp = smartApi.ltpData("NSE", "Nifty 50", "99926000")['data']['ltp']
        time.sleep(1.5)

        to_date = abhi.strftime("%Y-%m-%d %H:%M")
        from_date = (abhi - dt.timedelta(days=3)).strftime("%Y-%m-%d 09:15")

        res = smartApi.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": "FIVE_MINUTE",
            "fromdate": from_date,
            "todate": to_date
        })

        if res.get('status') and res.get('data'):
            df = pd.DataFrame(res['data'], columns=['Time', 'Open', 'High', 'Low', 'Close', 'Volume'])
            df = calculate_indicators(df)

            curr = df.iloc[-1]
            prev = df.iloc[-2]
            ema9 = round(curr['ema9'], 2)
            ema15 = round(curr['ema15'], 2)
            ema50 = round(curr['ema50'], 2)
            adx_val = round(curr['adx'], 2)

            current_signal = None
            opt_type = None
            confirm_reason = ""

            if adx_val > 16.5:
                # CALL CONFIRM
                ema_cross_up = (prev['ema9'] <= prev['ema15']) and (curr['ema9'] > curr['ema15'])
                sr_break_up = curr['Close'] > curr['res10']
                macd_bull = curr['macd'] > curr['macd_signal']
                trend_bull = (curr['st_dir'] == 1) or (curr['Close'] > curr['ema50'])

                if (ema_cross_up or sr_break_up) and macd_bull and trend_bull:
                    current_signal = "BUY CALL"
                    opt_type = "CE"
                    confirm_reason = "EMA 9/15 Cross" if ema_cross_up else "SR(10) Breakout"

                # PUT CONFIRM
                ema_cross_down = (prev['ema9'] >= prev['ema15']) and (curr['ema9'] < curr['ema15'])
                sr_break_down = curr['Close'] < curr['sup10']
                macd_bear = curr['macd'] < curr['macd_signal']
                trend_bear = (curr['st_dir'] == -1) or (curr['Close'] < curr['ema50'])

                if (ema_cross_down or sr_break_down) and macd_bear and trend_bear:
                    current_signal = "BUY PUT"
                    opt_type = "PE"
                    confirm_reason = "EMA 9/15 Cross" if ema_cross_down else "SR(10) Breakout"

            if current_signal:
                if not live_mode:
                    print(f"👀 [OFF-MARKET WATCH {abhi.strftime('%H:%M:%S')}] Confirm Signal Dekha: {current_signal} ({confirm_reason}) | ADX: {adx_val}")
                elif current_signal != last_signal:
                    strike_found = find_low_premium_strike(smartApi, current_opts, nifty_ltp, opt_type)
                    if strike_found:
                        opt_symbol, opt_ltp = strike_found
                        buy_price = round(opt_ltp, 1)
                        t1 = round(buy_price + 4.0, 1)
                        t2 = round(buy_price + 6.0, 1)
                        t3 = round(buy_price + 9.0, 1)
                        sl_price = round(max(1.0, buy_price - 2.5), 1)

                        msg = (
                            f"🔔 JS ALGO CONFIRMED SIGNAL\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"⚡ Signal: {current_signal}\n"
                            f"✅ Logic: {confirm_reason} + MACD + Trend + ADX({adx_val})\n"
                            f"📌 Option: {opt_symbol}\n"
                            f"🟢 BUY PRICE: ₹{buy_price}\n"
                            f"🛡️ ANTI-HUNT SL: ₹{sl_price} (-2.5 pts)\n"
                            f"🎯 TARGET 1: ₹{t1}\n"
                            f"🎯 TARGET 2: ₹{t2}\n"
                            f"🎯 TARGET 3: ₹{t3}\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"📊 Nifty Spot: {nifty_ltp}\n"
                            f"📈 9 EMA: {ema9} | 15 EMA: {ema15} | 50 EMA: {ema50}"
                        )
                        telegram_bhejo(msg)
                        last_signal = current_signal
                    else:
                        print(f"⚠️ {current_signal} confirm hua par ₹6–₹10 zone ka strike nahi mila.")
    except Exception as e:
        print(f"⚠️ Error: {e}")
        time.sleep(5)

    time.sleep(30)
