import os
import time
import datetime as dt
import requests
import pandas as pd
import numpy as np
import pyotp

from dotenv import load_dotenv
from SmartApi import SmartConnect

load_dotenv()

# =====================================================
# JS NIFTY ADVANCED ALGO
# LIVE MARKET DATA + TELEGRAM + PAPER TRADING ONLY
# =====================================================

API_KEY = “PWteqQyK"
CLIENT_CODE = “J53344693"
PIN =  "1992"
TOTP_SECRET =  "ZU4PXBTL546UV3AKOJSOK2PPTY"

BOT_TOKEN =  "9274842150:AAG16_g8uks1ute_sEfT5I3G91P_0V5YZ-A"
CHAT_ID =  "8614440597"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

START_TIME = dt.time(9, 15)
END_TIME = dt.time(15, 30)

PREMIUM_MIN = 6.0
PREMIUM_MAX = 10.0

ADX_MIN = 16.5
SCAN_INTERVAL = 30

PAPER_TRADE = None
LAST_SIGNAL_CANDLE = None

# =====================================================
# TIME AND TELEGRAM
# =====================================================

def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None)


def telegram_bhejo(message):
    if not BOT_TOKEN or not CHAT_ID:
        print(message)
        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        requests.post(
            url,
            data={"chat_id": CHAT_ID, "text": message},
            timeout=10
        )
    except Exception as e:
        print("Telegram Error:", e)


def market_open():
    current = now_ist().time()
    return START_TIME <= current <= END_TIME


# =====================================================
# ANGEL ONE LOGIN
# =====================================================

required = [
    API_KEY, CLIENT_CODE, PIN,
    TOTP_SECRET, BOT_TOKEN, CHAT_ID
]

if not all(required):
    raise ValueError("Missing credentials. Check your .env file.")

smartApi = SmartConnect(api_key=API_KEY)

totp = pyotp.TOTP(TOTP_SECRET).now()

login = smartApi.generateSession(
    CLIENT_CODE,
    PIN,
    totp
)

if not login.get("status"):
    raise RuntimeError(
        "Angel One login failed: " + str(login.get("message"))
    )

telegram_bhejo(
    "🟢 JS ADVANCED ALGO STARTED\n"
    "Mode: PAPER TRADING ONLY\n"
    "Market Data: LIVE\n"
    "Trading Window: 9:15 AM - 3:30 PM"
)

# =====================================================
# INSTRUMENT MASTER
# =====================================================

MASTER_URL = (
    "https://margincalculator.angelbroking.com/"
    "OpenAPI_File/files/OpenAPIScripMaster.json"
)

response = requests.get(MASTER_URL, timeout=30)
response.raise_for_status()

df_inst = pd.DataFrame(response.json())

nifty_opts = df_inst[
    (df_inst["name"] == "NIFTY") &
    (df_inst["instrumenttype"] == "OPTIDX")
].copy()

nifty_opts["expiry_dt"] = pd.to_datetime(
    nifty_opts["expiry"],
    format="%d%b%Y",
    errors="coerce"
)

nifty_opts["strike_num"] = (
    pd.to_numeric(nifty_opts["strike"], errors="coerce") / 100
)

# =====================================================
# MARKET DATA
# =====================================================

def get_spot():
    result = smartApi.ltpData(
        "NSE", "Nifty 50", "99926000"
    )

    if not result.get("status"):
        raise RuntimeError("NIFTY spot data unavailable")

    return float(result["data"]["ltp"])


def get_candles():
    now = now_ist()

    result = smartApi.getCandleData({
        "exchange": "NSE",
        "symboltoken": "99926000",
        "interval": "FIVE_MINUTE",
        "fromdate": (
            now - dt.timedelta(days=5)
        ).strftime("%Y-%m-%d 09:15"),
        "todate": now.strftime("%Y-%m-%d %H:%M")
    })

    if not result.get("status") or not result.get("data"):
        return None

    df = pd.DataFrame(
        result["data"],
        columns=[
            "Time", "Open", "High",
            "Low", "Close", "Volume"
        ]
    )

    for col in ["Open", "High", "Low", "Close", "Volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna().reset_index(drop=True)

    if len(df) < 60:
        return None

    # Use completed candles only
    df = df.iloc[:-1].copy()

    if len(df) < 50:
        return None

    return df.reset_index(drop=True)


# =====================================================
# TECHNICAL INDICATORS
# =====================================================

def calculate_indicators(df):

    close = df["Close"]
    high = df["High"]
    low = df["Low"]

    df["EMA9"] = close.ewm(
        span=9, adjust=False
    ).mean()

    df["EMA15"] = close.ewm(
        span=15, adjust=False
    ).mean()

    df["EMA50"] = close.ewm(
        span=50, adjust=False
    ).mean()

    # MACD
    ema12 = close.ewm(
        span=12, adjust=False
    ).mean()

    ema26 = close.ewm(
        span=26, adjust=False
    ).mean()

    df["MACD"] = ema12 - ema26

    df["MACD_SIGNAL"] = df["MACD"].ewm(
        span=9, adjust=False
    ).mean()

    df["MACD_HIST"] = (
        df["MACD"] - df["MACD_SIGNAL"]
    )

    # TRUE RANGE
    prev_close = close.shift(1)

    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs()
    ], axis=1).max(axis=1)

    atr = tr.ewm(
        alpha=1/14, adjust=False
    ).mean()

    df["ATR"] = atr

    # ADX
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move, 0
        ),
        index=df.index
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move, 0
        ),
        index=df.index
    )

    plus_di = (
        100 * plus_dm.ewm(
            alpha=1/14, adjust=False
        ).mean() / atr.replace(0, np.nan)
    )

    minus_di = (
        100 * minus_dm.ewm(
            alpha=1/14, adjust=False
        ).mean() / atr.replace(0, np.nan)
    )

    dx = (
        100 * (plus_di - minus_di).abs() /
        (plus_di + minus_di).replace(0, np.nan)
    )

    df["ADX"] = dx.ewm(
        alpha=1/14, adjust=False
    ).mean()

    df["PLUS_DI"] = plus_di
    df["MINUS_DI"] = minus_di

    # Supertrend
    multiplier = 3.0

    hl2 = (high + low) / 2

    upper = hl2 + multiplier * atr
    lower = hl2 - multiplier * atr

    supertrend = pd.Series(
        index=df.index, dtype=float
    )

    direction = pd.Series(
        index=df.index, dtype=int
    )

    direction.iloc[0] = 1
    supertrend.iloc[0] = lower.iloc[0]

    for i in range(1, len(df)):

        if close.iloc[i] > upper.iloc[i - 1]:
            direction.iloc[i] = 1

        elif close.iloc[i] < lower.iloc[i - 1]:
            direction.iloc[i] = -1

        else:
            direction.iloc[i] = direction.iloc[i - 1]

        if direction.iloc[i] == 1:
            supertrend.iloc[i] = lower.iloc[i]

        else:
            supertrend.iloc[i] = upper.iloc[i]

    df["SUPERTREND"] = supertrend
    df["ST_DIRECTION"] = direction

    # SR Channel (10)
    df["RESISTANCE"] = high.shift(1).rolling(10).max()
    df["SUPPORT"] = low.shift(1).rolling(10).min()

    return df.dropna().reset_index(drop=True)


# =====================================================
# SMART BALANCED CONFIRMATION
# =====================================================

def get_confirmed_signal(df):

    if len(df) < 5:
        return None

    previous = df.iloc[-2]
    current = df.iloc[-1]

    # EMA cross
    bullish_cross = (
        previous["EMA9"] <= previous["EMA15"]
        and current["EMA9"] > current["EMA15"]
    )

    bearish_cross = (
        previous["EMA9"] >= previous["EMA15"]
        and current["EMA9"] < current["EMA15"]
    )

    # SR breakout
    bullish_breakout = (
        current["Close"] > current["RESISTANCE"]
    )

    bearish_breakout = (
        current["Close"] < current["SUPPORT"]
    )

    bullish_trigger = (
        bullish_cross or bullish_breakout
    )

    bearish_trigger = (
        bearish_cross or bearish_breakout
    )

    # MACD confirmation
    bullish_macd = (
        current["MACD"] > current["MACD_SIGNAL"]
        and current["MACD_HIST"] > 0
    )

    bearish_macd = (
        current["MACD"] < current["MACD_SIGNAL"]
        and current["MACD_HIST"] < 0
    )

    # Supertrend OR EMA50 confirmation
    bullish_trend = (
        current["ST_DIRECTION"] == 1
        or current["Close"] > current["EMA50"]
    )

    bearish_trend = (
        current["ST_DIRECTION"] == -1
        or current["Close"] < current["EMA50"]
    )

    adx_confirm = current["ADX"] > ADX_MIN

    if (
        bullish_trigger
        and bullish_macd
        and bullish_trend
        and adx_confirm
    ):
        return "CE"

    if (
        bearish_trigger
        and bearish_macd
        and bearish_trend
        and adx_confirm
    ):
        return "PE"

    return None


# =====================================================
# LOW PREMIUM OPTION SCANNER
# =====================================================

def find_low_premium_option(spot, option_type):

    today = pd.Timestamp(now_ist().date())

    valid = nifty_opts[
        nifty_opts["expiry_dt"] >= today
    ]

    if valid.empty:
        return None

    expiry = valid["expiry_dt"].min()

    expiry_options = valid[
        valid["expiry_dt"] == expiry
    ].copy()

    atm = round(spot / 50) * 50

    # Scan OTM strikes in the signal direction
    if option_type == "CE":
        candidates = expiry_options[
            expiry_options["strike_num"] > atm
        ].copy()

    else:
        candidates = expiry_options[
            expiry_options["strike_num"] < atm
        ].copy()

    if candidates.empty:
        return None

    candidates["distance"] = (
        candidates["strike_num"] - atm
    ).abs()

    candidates = candidates.sort_values("distance")

    best = None
    best_distance = float("inf")

    # Limit requests to avoid excessive API calls
    for _, option in candidates.head(30).iterrows():

        try:
            result = smartApi.ltpData(
                "NFO",
                str(option["symbol"]),
                str(option["token"])
            )

            if not result.get("status"):
                continue

            premium = float(result["data"]["ltp"])

            if PREMIUM_MIN <= premium <= PREMIUM_MAX:

                distance = abs(premium - 8.0)

                if distance < best_distance:

                    best_distance = distance

                    best = {
                        "symbol": str(option["symbol"]),
                        "token": str(option["token"]),
                        "premium": premium,
                        "strike": float(option["strike_num"]),
                        "expiry": str(option["expiry"])
                    }

        except Exception as e:
            print("Option scan error:", e)

        time.sleep(0.25)

    return best


# =====================================================
# PAPER TRADE CREATION
# =====================================================

def create_paper_trade(option, option_type, spot, df):

    entry = round(option["premium"], 2)

    sl = round(entry - 2.5, 2)

    target1 = round(entry + 4, 2)
    target2 = round(entry + 6, 2)
    target3 = round(entry + 9, 2)

    trade = {
        "symbol": option["symbol"],
        "token": option["token"],
        "type": option_type,
        "entry": entry,
        "sl": sl,
        "t1": target1,
        "t2": target2,
        "t3": target3,
        "t1_done": False,
        "t2_done": False,
        "spot": spot,
        "status": "OPEN",
        "created": now_ist()
    }

    telegram_bhejo(
        "🔔 JS ADVANCED CONFIRMED SIGNAL\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🧪 MODE: PAPER TRADE ONLY\n"
        f"⚡ SIGNAL: BUY {option_type}\n"
        f"📌 OPTION: {option['symbol']}\n"
        f"📅 EXPIRY: {option['expiry']}\n"
        f"📊 NIFTY SPOT: {spot}\n"
        f"🟢 ENTRY: ₹{entry}\n"
        f"🛑 STOP LOSS: ₹{sl}\n"
        f"🎯 TARGET 1: ₹{target1}\n"
        f"🎯 TARGET 2: ₹{target2}\n"
        f"🎯 TARGET 3: ₹{target3}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📈 EMA9: {df.iloc[-1]['EMA9']:.2f}\n"
        f"📉 EMA15: {df.iloc[-1]['EMA15']:.2f}\n"
        f"📊 ADX: {df.iloc[-1]['ADX']:.2f}\n"
        f"📊 MACD: {df.iloc[-1]['MACD']:.2f}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ Educational simulation. No real order placed."
    )

    return trade


# =====================================================
# PAPER TRADE MONITOR
# =====================================================

def monitor_paper_trade():

    global PAPER_TRADE

    if PAPER_TRADE is None:
        return

    trade = PAPER_TRADE

    try:
        result = smartApi.ltpData(
            "NFO",
            trade["symbol"],
            trade["token"]
        )

        if not result.get("status"):
            return

        ltp = float(result["data"]["ltp"])

    except Exception as e:
        print("Trade monitoring error:", e)
        return

    if ltp <= trade["sl"]:

        telegram_bhejo(
            "🛑 PAPER STOP LOSS HIT\n"
            f"Option: {trade['symbol']}\n"
            f"Entry: ₹{trade['entry']}\n"
            f"Exit: ₹{ltp}"
        )

        trade["status"] = "SL HIT"
        PAPER_TRADE = None
        return

    if ltp >= trade["t1"] and not trade["t1_done"]:

        telegram_bhejo(
            f"🎯 PAPER TARGET 1 HIT\n"
            f"{trade['symbol']}\n"
            f"Premium: ₹{ltp}"
        )

        trade["t1_done"] = True

    if ltp >= trade["t2"] and not trade["t2_done"]:

        telegram_bhejo(
            f"🎯 PAPER TARGET 2 HIT\n"
            f"{trade['symbol']}\n"
            f"Premium: ₹{ltp}"
        )

        trade["t2_done"] = True

    if ltp >= trade["t3"]:

        telegram_bhejo(
            "🏆 PAPER TARGET 3 HIT\n"
            f"Option: {trade['symbol']}\n"
            f"Entry: ₹{trade['entry']}\n"
            f"Exit: ₹{ltp}"
        )

        trade["status"] = "T3 HIT"
        PAPER_TRADE = None


# =====================================================
# MAIN SCANNER
# =====================================================

def main():

    global PAPER_TRADE
    global LAST_SIGNAL_CANDLE

    telegram_bhejo(
        "🟢 JS Algo Scanner Ready\n"
        "Waiting for market opening at 9:15 AM."
    )

    last_closed_message_date = None

    while True:

        now = now_ist()

        if now.time() < START_TIME:
            time.sleep(15)
            continue

        if now.time() > END_TIME:

            if last_closed_message_date != now.date():

                telegram_bhejo(
                    "🔴 MARKET SESSION CLOSED\n"
                    "JS Algo scanning stopped for today."
                )

                last_closed_message_date = now.date()

            PAPER_TRADE = None
            time.sleep(60)
            continue

        try:

            # Monitor existing simulated position
            if PAPER_TRADE is not None:
                monitor_paper_trade()

            # Only one active simulated trade
            if PAPER_TRADE is not None:
                time.sleep(SCAN_INTERVAL)
                continue

            spot = get_spot()

            candles = get_candles()

            if candles is None:
                time.sleep(SCAN_INTERVAL)
                continue

            df = calculate_indicators(candles)

            signal = get_confirmed_signal(df)

            if signal is None:
                time.sleep(SCAN_INTERVAL)
                continue

            candle_id = str(df.iloc[-1]["Time"])

            # Prevent repeated signals from the same candle
            if candle_id == LAST_SIGNAL_CANDLE:
                time.sleep(SCAN_INTERVAL)
                continue

            option = find_low_premium_option(
                spot,
                signal
            )

            if option is None:

                print(
                    "No option found in ₹6-₹10 premium zone."
                )

                time.sleep(SCAN_INTERVAL)
                continue

            PAPER_TRADE = create_paper_trade(
                option,
                signal,
                spot,
                df
            )

            LAST_SIGNAL_CANDLE = candle_id

        except Exception as e:

            print(
                f"⚠️ Scanner Error: {e}"
            )

            time.sleep(5)

        time.sleep(SCAN_INTERVAL)


if __name__ == "__main__":
    main()
