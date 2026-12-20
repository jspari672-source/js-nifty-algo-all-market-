#!/usr/bin/env python3
"""Indian Stocks & Index Options Scanner (IST) with Telegram Alerts.
Standard library only - no pip install needed.

Modes:
  python3 india_scanner.py auto   # Market hours: ORB + Index Options | Off-hours: Daily setups
  python3 india_scanner.py daily  # Daily setups on Nifty 50 / liquid stocks
  python3 india_scanner.py orb    # 15-min Opening Range Breakout (9:15 - 9:30 AM IST)
"""

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; india-trader-scanner/1.0)"
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Nifty 50 + Liquid Indian Stocks
STOCKS = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
    "LT.NS", "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "BHARTIARTL.NS",
    "ITC.NS", "HINDUNILVR.NS", "BAJFINANCE.NS", "MARUTI.NS", "TATAMOTORS.NS",
    "SUNPHARMA.NS", "TITAN.NS", "M&M.NS", "NTPC.NS", "POWERGRID.NS",
    "ADANIENT.NS", "ADANIPORTS.NS", "TATASTEEL.NS", "JSWSTEEL.NS", "WIPRO.NS",
    "HCLTECH.NS", "COALINDIA.NS", "ONGC.NS", "BAJAJFINSV.NS", "ULTRACEMCO.NS",
]

# Major Indian Indices for Option Strike Suggestions
INDICES = [
    ("^NSEI", "NIFTY", 50),
    ("^NSEBANK", "BANKNIFTY", 100),
    ("^BSESN", "SENSEX", 100),
]

BAR_MIN = 5
OPEN_TIME = datetime.time(9, 15)
CLOSE_TIME = datetime.time(15, 30)
STATE_FILE = "india_scanner_state.json"


def now_ist():
    return datetime.datetime.now(IST)


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_chart(symbol, rng="5d", interval="5m"):
    encoded = urllib.parse.quote(symbol, safe="")
    path = f"/v8/finance/chart/{encoded}?range={rng}&interval={interval}"
    last_err = None
    for host in YAHOO_HOSTS:
        try:
            raw = http_get(host + path)
            doc = json.loads(raw)
            res = (doc.get("chart") or {}).get("result")
            if not res:
                return None
            r0 = res[0]
            q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            ts = r0.get("timestamp") or []
            return {
                "t": ts,
                "o": q.get("open") or [],
                "h": q.get("high") or [],
                "l": q.get("low") or [],
                "c": q.get("close") or [],
                "v": q.get("volume") or [],
                "meta": r0.get("meta") or {},
            }
        except Exception as e:
            last_err = e
            time.sleep(0.5)
    print(f"[WARN] {symbol}: {last_err}", file=sys.stderr)
    return None


def send_telegram(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "9211245162:AAEaFJralBido87IvC32lVgKjnHXRkI1Oio").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()
    if not token or not chat_id:
        print("[INFO] Telegram secrets missing; printing message only:\n" + text)
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except Exception as e:
        print(f"[WARN] Telegram send failed: {e}", file=sys.stderr)
        return False


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}
    return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    return 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)


def daily_setups(series):
    closes = [float(c) for c in series["c"] if c is not None]
    if len(closes) < 30:
        return [], None
    last = closes[-1]
    prev = closes[-2]
    hi20 = max(closes[-21:-1])
    ma20 = sum(closes[-20:]) / 20.0
    ma20_prev = sum(closes[-21:-1]) / 20.0
    run = (closes[-6] / closes[-16]) - 1.0
    rng5 = (max(closes[-5:]) - min(closes[-5:])) / last
    r = rsi(closes)
    r_prev = rsi(closes[:-1])

    tags = []
    if last > hi20:
        tags.append("20D Breakout")
    if run > 0.10 and rng5 < 0.05:
        tags.append("Bull Flag")
    if prev < ma20_prev and last > ma20:
        tags.append("Reclaim MA20")
    if r is not None and r < 30:
        tags.append("Oversold")
    if r_prev is not None and r_prev < 30 and last > prev:
        tags.append("Oversold Bounce")
    return tags, {"price": last, "rsi": round(r, 1) if r else 0.0, "ma20": ma20}


def today_5m_bars(series, today):
    bars = []
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        h = series["h"][i]
        l = series["l"][i]
        if c is None or h is None or l is None:
            continue
        dt = datetime.datetime.fromtimestamp(int(ts), tz=IST)
        if dt.date() != today:
            continue
        if dt.time() < OPEN_TIME or dt.time() >= CLOSE_TIME:
            continue
        if dt.minute % BAR_MIN != 0:
            continue
        bars.append({"dt": dt, "h": float(h), "l": float(l), "c": float(c)})
    return bars


def check_orb(bars, n_range=3):
    """n_range=3 -> first 15 minutes (9:15, 9:20, 9:25 IST)."""
    if len(bars) <= n_range:
        return None
    rng = bars[:n_range]
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    last = bars[-1]
    or_height = max(oh - ol, last["c"] * 0.002)

    if last["c"] > oh:
        return {
            "side": "BUY / CE",
            "entry": last["c"],
            "or_high": oh,
            "or_low": ol,
            "sl": ol,
            "t1": last["c"] + or_height * 0.8,
            "t2": last["c"] + or_height * 1.5,
            "at": last["dt"].strftime("%H:%M IST"),
        }
    if last["c"] < ol:
        return {
            "side": "SELL / PE",
            "entry": last["c"],
            "or_high": oh,
            "or_low": ol,
            "sl": oh,
            "t1": last["c"] - or_height * 0.8,
            "t2": last["c"] - or_height * 1.5,
            "at": last["dt"].strftime("%H:%M IST"),
        }
    return None


def atm_strike(spot, step):
    return int(round(spot / step) * step)


def run_daily():
    today_str = now_ist().strftime("%Y-%m-%d")
    lines = [f"<b>INDIA DAILY SCAN ({today_str})</b>"]
    hits = []
    for sym in STOCKS:
        s = yahoo_chart(sym, rng="3mo", interval="1d")
        if not s:
            continue
        tags, info = daily_setups(s)
        if tags:
            clean = sym.replace(".NS", "")
            hits.append(f"• <b>{clean}</b> — ₹{info['price']:,.2f} | RSI {info['rsi']} | {', '.join(tags)}")
        time.sleep(0.2)

    if hits:
        lines.append(f"Matched {len(hits)} stocks:\n" + "\n".join(hits[:20]))
    else:
        lines.append("Aaj koi daily setup match nahi hua.")
    msg = "\n".join(lines)
    print(msg)
    send_telegram(msg)


def run_orb():
    now = now_ist()
    today = now.date()
    today_str = today.strftime("%Y-%m-%d")
    state = load_state()
    if state.get("date") != today_str:
        state = {"date": today_str, "sent": []}

    sent_set = set(state.get("sent", []))
    new_alerts = []

    # 1) Index Options (NIFTY, BANKNIFTY, SENSEX)
    for ysym, label, step in INDICES:
        s = yahoo_chart(ysym, rng="5d", interval="5m")
        if not s:
            continue
        bars = today_5m_bars(s, today)
        hit = check_orb(bars, n_range=3)
        if hit:
            key = f"IDX_{label}_{hit['side']}"
            if key not in sent_set:
                strike = atm_strike(hit["entry"], step)
                opt_type = "CE" if "CE" in hit["side"] else "PE"
                new_alerts.append(
                    f"<b>[INDEX OPTION] {label} {strike} {opt_type}</b> ({hit['side']})\n"
                    f"Spot: ₹{hit['entry']:,.2f} | Time: {hit['at']}\n"
                    f"OR: ₹{hit['or_low']:,.2f} – ₹{hit['or_high']:,.2f}\n"
                    f"Spot SL: ₹{hit['sl']:,.2f} | T1: ₹{hit['t1']:,.2f} | T2: ₹{hit['t2']:,.2f}"
                )
                sent_set.add(key)
        time.sleep(0.2)

    # 2) Stocks ORB
    for sym in STOCKS:
        s = yahoo_chart(sym, rng="5d", interval="5m")
        if not s:
            continue
        bars = today_5m_bars(s, today)
        hit = check_orb(bars, n_range=3)
        if hit:
            clean = sym.replace(".NS", "")
            key = f"STK_{clean}_{hit['side']}"
            if key not in sent_set:
                new_alerts.append(
                    f"• <b>{clean}</b> [{hit['side']}] ₹{hit['entry']:,.2f} "
                    f"| SL ₹{hit['sl']:,.2f} | T1 ₹{hit['t1']:,.2f} ({hit['at']})"
                )
                sent_set.add(key)
        time.sleep(0.2)

    state["sent"] = sorted(sent_set)
    save_state(state)

    if new_alerts:
        msg = (
            f"<b>INDIA ORB ALERT — {now.strftime('%d %b %H:%M IST')}</b>\n\n"
            + "\n\n".join(new_alerts[:15])
            + "\n\n<i>Note: Educational rule scan. Confirm candle close & volume before trade.</i>"
        )
        print(msg)
        send_telegram(msg)
    else:
        print(f"No new ORB alerts at {now.strftime('%H:%M IST')}.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="auto", choices=["auto", "daily", "orb"])
    a = ap.parse_args()

    now = now_ist()
    if a.mode == "daily":
        run_daily()
    elif a.mode == "orb":
        run_orb()
    else:
        # auto: weekday 9:30 AM to 3:30 PM IST -> orb, otherwise daily
        if now.weekday() < 5 and datetime.time(9, 30) <= now.time() <= CLOSE_TIME:
            run_orb()
        else:
            run_daily()


if __name__ == "__main__":
    main()
