"""هشدار تلگرام برای شکست POC روز قبل (کندل ۵ دقیقه‌ای بسته‌شده)."""
import json, os, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

SYMBOLS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
           "TRXUSDT", "DOGEUSDT", "XLMUSDT", "LINKUSDT"]
API = "https://data-api.binance.vision/api/v3/klines"
NY = ZoneInfo("America/New_York")
LOCAL = timezone(timedelta(hours=3, minutes=30))
STATE = Path("poc_state.json")
ROWS, VALUE_AREA = 200, 0.70
M5 = 300_000

def ms(dt): return int(dt.timestamp() * 1000)
def local(t): return datetime.fromtimestamp(t / 1000, LOCAL).strftime("%H:%M")

def session(now):
    """آخرین روزی که سشن نیویورک آن تمام شده است."""
    d = now.astimezone(NY).date()
    while datetime(d.year, d.month, d.day, 17, tzinfo=NY) > now:
        d -= timedelta(days=1)
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)   # باز شدن توکیو
    ny_open = datetime(d.year, d.month, d.day, 8, tzinfo=NY)
    end = datetime(d.year, d.month, d.day, 17, tzinfo=NY)
    return d, start, ny_open, end

def klines(symbol, interval, start_ms, end_ms):
    """کندل‌هایی که باز شدنشان در [start, end) است."""
    out = []
    while start_ms < end_ms:
        r = requests.get(API, params={"symbol": symbol, "interval": interval,
                         "startTime": start_ms, "endTime": end_ms - 1, "limit": 1000}, timeout=20)
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        out += [{"t": k[0], "o": float(k[1]), "h": float(k[2]), "l": float(k[3]),
                 "c": float(k[4]), "v": float(k[5])} for k in batch]
        start_ms = batch[-1][0] + 1
    return out

def profile(candles):
    lo = min(c["l"] for c in candles); hi = max(c["h"] for c in candles)
    step = (hi - lo) / ROWS or 1e-12
    bins = [0.0] * ROWS
    for c in candles:   # حجم هر کندل به‌طور یکنواخت بین کف و سقفش پخش می‌شود
        a = min(int((c["l"] - lo) / step), ROWS - 1)
        b = min(int((c["h"] - lo) / step), ROWS - 1)
        for i in range(a, b + 1):
            bins[i] += c["v"] / (b - a + 1)
    p = max(range(ROWS), key=bins.__getitem__)
    a = b = p; total = bins[p]; target = sum(bins) * VALUE_AREA
    while total < target and (a > 0 or b < ROWS - 1):
        below = bins[a - 1] if a > 0 else -1
        above = bins[b + 1] if b < ROWS - 1 else -1
        if above >= below: b += 1; total += bins[b]
        else: a -= 1; total += bins[a]
    return lo + (p + 0.5) * step, lo + (b + 1) * step, lo + a * step   # POC, VAH, VAL

def signals(candles, poc):
    armed = {"up": True, "down": True}
    count = {"up": 0, "down": 0}
    out = []
    for c in candles:
        close_t = c["t"] + M5
        d = "up" if c["o"] < poc < c["c"] else "down" if c["o"] > poc > c["c"] else None
        if d and armed[d]:
            armed[d] = False; count[d] += 1
            out.append({"dir": d, "t": close_t, "price": c["c"], "n": count[d]})
        if close_t % (3 * M5) == 0:   # بسته شدن کندل ۱۵ دقیقه‌ای
            if c["c"] < poc: armed["up"] = True
            elif c["c"] > poc: armed["down"] = True
    return out

def fmt(x): return f"{x:,.2f}" if x >= 100 else f"{x:.4f}" if x >= 1 else f"{x:.6f}"

def message(sym, s, lv, sent_ms):
    head = "🟢 شکست POC رو به بالا" if s["dir"] == "up" else "🔴 شکست POC رو به پایین"
    lines = [f"{head} | {sym}"]
    if lv["weekend"]:
        lines.append("⚠️ داده‌ی آخر هفته")
    lines += ["تایم‌فریم: 5m",
              f"بسته شدن کندل: {local(s['t'])}",
              f"ارسال پیام: {local(sent_ms)}",
              f"قیمت بسته شدن: {fmt(s['price'])}",
              f"POC دیروز: {fmt(lv['poc'])}",
              f"فاصله از POC: {(s['price'] / lv['poc'] - 1) * 100:+.2f}%",
              f"VAH: {fmt(lv['vah'])} | VAL: {fmt(lv['val'])}",
              f"سقف نیویورک دیروز: {fmt(lv['ny_high'])}",
              f"کف نیویورک دیروز: {fmt(lv['ny_low'])}",
              f"شکست شماره {s['n']} امروز در این جهت",
              f"https://www.tradingview.com/chart/?symbol=BINANCE:{sym}"]
    return "\n".join(lines)

def send(text):
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text}, timeout=20)
    if not r.ok:   # آدرس شامل توکن است، پس خود خطا چاپ نمی‌شود
        raise RuntimeError(f"Telegram error {r.status_code}")

def levels(sym, now):
    d, start, ny_open, end = session(now)
    m1 = klines(sym, "1m", ms(start), ms(end))
    ny = [c for c in m1 if c["t"] >= ms(ny_open)]
    poc, vah, val = profile(m1)
    return {"poc": poc, "vah": vah, "val": val, "weekend": d.weekday() >= 5, "day": str(d),
            "ny_high": max(c["h"] for c in ny), "ny_low": min(c["l"] for c in ny)}, ms(end)

def main():
    now = datetime.now(timezone.utc)
    test = os.environ.get("TEST_MODE") == "true"
    first = not STATE.exists()
    state = {} if first else json.loads(STATE.read_text())
    failed = []
    for sym in ["BTCUSDT"] if test else SYMBOLS:
        try:
            lv, end_ms = levels(sym, now)
            if test:
                s = {"dir": "up", "t": ms(now) // M5 * M5, "price": lv["poc"], "n": 1}
                send("پیام آزمایشی (سیگنال واقعی نیست)\n" + message(sym, s, lv, ms(now)))
                continue
            closed = ms(now) // M5 * M5   # فقط کندل‌های بسته‌شده
            for s in signals(klines(sym, "5m", end_ms, closed), lv["poc"]):
                key = f"{lv['day']}|{sym}|{s['dir']}|{s['t']}"
                if key in state:
                    continue
                if not first:
                    send(message(sym, s, lv, int(time.time() * 1000)))
                state[key] = s["t"]
        except Exception as e:
            print(f"{sym}: {e}", file=sys.stderr)
            failed.append(sym)
    if not test:
        if first:
            send("ربات POC فعال شد. از این لحظه شکست‌های جدید ارسال می‌شوند.")
        cutoff = ms(now - timedelta(days=5))
        STATE.write_text(json.dumps({k: v for k, v in state.items() if v > cutoff}, indent=0))
    if failed:
        sys.exit(f"failed: {', '.join(failed)}")

if __name__ == "__main__":
    main()
