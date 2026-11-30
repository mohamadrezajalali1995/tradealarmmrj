#!/usr/bin/env python3
"""
RSI zone-entry alert bot -> Telegram.

Alerts (once per closed candle) when RSI(14) on the 15m timeframe
  - crosses ABOVE 60  (enters the upper zone), or
  - crosses BELOW 40  (enters the lower zone).

Only closed candles are used, so alerts never fire on an unfinished candle.
No third-party packages needed (standard library only).

Env vars:
  TELEGRAM_TOKEN    bot token from @BotFather
  TELEGRAM_CHAT_ID  your chat id
  DRY_RUN=1         print alerts instead of sending them
Usage:
  python rsi_alert.py          normal run
  python rsi_alert.py --test   send a test message to Telegram
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ------------------------- CONFIG (edit here) -------------------------
SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "TRXUSDT", "DOGEUSDT", "XLMUSDT", "LINKUSDT",
]
TIMEFRAME_MIN = 15       # 15-minute candles
RSI_LEN = 14             # TradingView default
UPPER = 60
LOWER = 40
CANDLES = 300            # history used to warm up RSI
LOOKBACK_CLOSED = 3      # re-check the last N closed candles (covers delayed runs)
STATE_FILE = "state.json"
LOCAL_TZ = timezone(timedelta(hours=3, minutes=30))  # Tehran; change if you like
LOCAL_TZ_NAME = "Tehran"
# ----------------------------------------------------------------------

TF_MS = TIMEFRAME_MIN * 60 * 1000
HEADERS = {"User-Agent": "Mozilla/5.0 (rsi-alert-bot)"}


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


# ---- data sources: each returns [(open_time_ms, close_price), ...] ascending ----
def src_binance(symbol):
    q = urllib.parse.urlencode(
        {"symbol": symbol, "interval": f"{TIMEFRAME_MIN}m", "limit": CANDLES})
    data = http_json(f"https://data-api.binance.vision/api/v3/klines?{q}")
    return [(int(k[0]), float(k[4])) for k in data]


def src_bybit(symbol):
    q = urllib.parse.urlencode(
        {"category": "spot", "symbol": symbol,
         "interval": str(TIMEFRAME_MIN), "limit": CANDLES})
    data = http_json(f"https://api.bybit.com/v5/market/kline?{q}")
    rows = data["result"]["list"]          # newest first
    return sorted((int(k[0]), float(k[4])) for k in rows)


def src_okx(symbol):
    inst = symbol.replace("USDT", "-USDT")
    q = urllib.parse.urlencode(
        {"instId": inst, "bar": f"{TIMEFRAME_MIN}m", "limit": CANDLES})
    data = http_json(f"https://www.okx.com/api/v5/market/candles?{q}")
    rows = data["data"]                    # newest first
    return sorted((int(k[0]), float(k[4])) for k in rows)


SOURCES = [("binance", src_binance), ("bybit", src_bybit), ("okx", src_okx)]


def fetch_closes(symbol):
    last_err = None
    for name, fn in SOURCES:
        try:
            candles = fn(symbol)
            if len(candles) < RSI_LEN * 3:
                raise ValueError("not enough candles")
            return name, candles
        except Exception as e:  # try next source
            last_err = f"{name}: {e}"
    raise RuntimeError(f"all sources failed for {symbol} ({last_err})")


# ---- RSI (Wilder / RMA, same method as TradingView's ta.rsi) ----
def rsi_series(closes, length=RSI_LEN):
    """Returns list of RSI values aligned with closes (None until warmed up)."""
    out = [None] * len(closes)
    if len(closes) <= length:
        return out
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:length]) / length
    avg_l = sum(losses[:length]) / length

    def to_rsi(g, l):
        if l == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[length] = to_rsi(avg_g, avg_l)
    for i in range(length, len(gains)):
        avg_g = (avg_g * (length - 1) + gains[i]) / length
        avg_l = (avg_l * (length - 1) + losses[i]) / length
        out[i + 1] = to_rsi(avg_g, avg_l)
    return out


def find_signals(candles, now_ms):
    """Return list of (open_time, kind, rsi_now, close) for entries into zones
    on the last LOOKBACK_CLOSED closed candles."""
    closed = [c for c in candles if c[0] + TF_MS <= now_ms]
    times = [c[0] for c in closed]
    closes = [c[1] for c in closed]
    rsi = rsi_series(closes)
    signals = []
    start = max(1, len(closed) - LOOKBACK_CLOSED)
    for i in range(start, len(closed)):
        prev, cur = rsi[i - 1], rsi[i]
        if prev is None or cur is None:
            continue
        if prev <= UPPER < cur:
            signals.append((times[i], "up", cur, closes[i]))
        elif prev >= LOWER > cur:
            signals.append((times[i], "down", cur, closes[i]))
    return signals


# ---- Telegram ----
def send_telegram(text):
    token = os.environ["TELEGRAM_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def fmt_price(p):
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:,.4f}"
    return f"{p:.6f}"


def build_message(symbol, kind, rsi_val, close, open_time):
    closed_at = datetime.fromtimestamp((open_time + TF_MS) / 1000, tz=LOCAL_TZ)
    if kind == "up":
        head = f"🟢 {symbol}\nRSI وارد ناحیه‌ی بالای {UPPER} شد"
    else:
        head = f"🔴 {symbol}\nRSI وارد ناحیه‌ی زیر {LOWER} شد"
    return (
        f"{head}\n"
        f"RSI({RSI_LEN}): {rsi_val:.1f}\n"
        f"قیمت بسته‌شدن: {fmt_price(close)}\n"
        f"تایم‌فریم: {TIMEFRAME_MIN}m\n"
        f"بسته‌شدن کندل: {closed_at:%H:%M} ({LOCAL_TZ_NAME})"
    )


# ---- state (dedupe) ----
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    new = json.dumps(state, indent=1, sort_keys=True)
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            if f.read() == new:
                return
    except FileNotFoundError:
        pass
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(new)


def main():
    if "--test" in sys.argv:
        send_telegram("✅ تست موفق: ربات هشدار RSI به تلگرام وصل است.")
        print("test message sent")
        return

    dry = os.environ.get("DRY_RUN") == "1"
    now_ms = int(time.time() * 1000)
    state = load_state()
    # drop alert keys older than 2 days
    cutoff = now_ms - 2 * 24 * 3600 * 1000
    state = {k: v for k, v in state.items() if v >= cutoff}

    errors = []
    for symbol in SYMBOLS:
        try:
            source, candles = fetch_closes(symbol)
        except Exception as e:
            errors.append(str(e))
            print(f"[WARN] {e}")
            continue
        for open_time, kind, rsi_val, close in find_signals(candles, now_ms):
            key = f"{symbol}|{open_time}|{kind}"
            if key in state:
                continue
            msg = build_message(symbol, kind, rsi_val, close, open_time)
            if dry:
                print("---- DRY RUN ----\n" + msg)
            else:
                send_telegram(msg)
                print(f"[ALERT] {symbol} {kind} RSI={rsi_val:.1f} via {source}")
            state[key] = open_time
    save_state(state)

    # if every symbol failed, make the run fail so you notice it in GitHub
    if len(errors) == len(SYMBOLS):
        sys.exit(1)


if __name__ == "__main__":
    main()
