import time
import datetime as dt
import requests
import pandas as pd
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

def telegram_bhejo(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=10)
    except Exception as e:
        print("Telegram Error:", e)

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

telegram_bhejo("🟢 JS Algo Full Signal Bot Chalu! Ab Buy Price, SL aur Target ke saath signals milenge.")
last_signal = None

while True:
    abhi = now_ist()
    if abhi.hour > 15 or (abhi.hour == 15 and abhi.minute >= 20):
        telegram_bhejo("🛑 3:20 PM IST ho gaye! JS Algo aaj ke liye band.")
        break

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
            ema9 = round(df['Close'].ewm(span=9, adjust=False).mean().iloc[-1], 2)
            ema21 = round(df['Close'].ewm(span=21, adjust=False).mean().iloc[-1], 2)

            atm_strike = round(nifty_ltp / 50) * 50
            opt_type = "CE" if ema9 > ema21 else "PE"
            current_signal = "BUY CALL" if ema9 > ema21 else "BUY PUT"

            strike_val = float(atm_strike * 100)
            match = current_opts[
                (current_opts['strike'].astype(float) == strike_val) &
                (current_opts['symbol'].str.endswith(opt_type))
            ]

            opt_symbol = f"NIFTY {atm_strike} {opt_type}"
            buy_price, sl_price, target_price = "N/A", "N/A", "N/A"

            if not match.empty:
                opt_symbol = match.iloc[0]['symbol']
                opt_token = match.iloc[0]['token']
                time.sleep(1.5)
                opt_ltp = smartApi.ltpData("NFO", opt_symbol, opt_token)['data']['ltp']
                buy_price = round(opt_ltp, 1)
                sl_price = round(opt_ltp * 0.85, 1)
                target_price = round(opt_ltp * 1.30, 1)

            if current_signal != last_signal:
                msg = (
                    f"🔔 JS ALGO FULL SIGNAL\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚡ Signal: {current_signal}\n"
                    f"📌 Option: {opt_symbol}\n"
                    f"🟢 BUY PRICE: ₹{buy_price}\n"
                    f"🛑 STOP-LOSS: ₹{sl_price}\n"
                    f"🎯 TARGET: ₹{target_price}\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"📊 Nifty Spot: {nifty_ltp}\n"
                    f"📈 9 EMA: {ema9} | 21 EMA: {ema21}"
                )
                telegram_bhejo(msg)
                last_signal = current_signal
    except Exception as e:
        print(f"⚠️ Error: {e}")
        time.sleep(5)

    time.sleep(30)
