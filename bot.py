import time
import base64
import requests

SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "LTCUSDT", "AVAXUSDT", "UNIUSDT", "AAVEUSDT", "SUIUSDT",
    "ENAUSDT", "LDOUSDT", "LINKUSDT", "DOGEUSDT", "ICPUSDT",
    "INJUSDT", "JTOUSDT", "ZECUSDT", "TIAUSDT", "DASHUSDT",
    "JUPUSDT", "TAOUSDT"
)

BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def fmt(val: float) -> str:
    if val >= 100:
        return f"{val:.2f}"
    elif val >= 1:
        return f"{val:.4f}"
    return f"{val:.5f}"

def scan_yearly_extremes():
    print("=== ГОДОВЫЕ МИНИМУМЫ И МАКСИМУМЫ (365 ДНЕЙ) ПО 22 МОНИТАМ ===", flush=True)
    print(f"{'МОНЕТА':10s} | {'ТЕКУЩАЯ':10s} | {'МИН. ЗА ГОД':11s} | {'ДО ДНА':8s} | {'МАКС. ЗА ГОД':12s} | {'ПОЗИЦИЯ'}", flush=True)
    print("-" * 78, flush=True)

    rows = []
    for sym in SYMBOLS:
        try:
            r = requests.get(
                BINANCE_URL,
                params={"symbol": sym, "interval": "1d", "limit": 365},
                timeout=15
            ).json()
            if not isinstance(r, list) or len(r) < 50:
                continue

            highs = [float(item[2]) for item in r]
            lows = [float(item[3]) for item in r]
            cur_price = float(r[-1][4])

            y_low = min(lows)
            y_high = max(highs)
            dist_to_low = round(((cur_price - y_low) / cur_price) * 100.0, 1)
            pos_pct = round(((cur_price - y_low) / (y_high - y_low)) * 100.0, 1) if y_high > y_low else 0.0

            rows.append((pos_pct, sym, cur_price, y_low, dist_to_low, y_high))
            time.sleep(0.05)
        except Exception as e:
            print(f"Ошибка {sym}: {e}", flush=True)

    rows.sort(key=lambda x: x[0])
    for pos_pct, sym, cur_p, y_low, dist_low, y_high in rows:
        print(f"{sym:10s} | {fmt(cur_p):10s} | {fmt(y_low):11s} | -{dist_low:5.1f}% | {fmt(y_high):12s} | {pos_pct:5.1f}% от дна", flush=True)

if __name__ == "__main__":
    scan_yearly_extremes()
