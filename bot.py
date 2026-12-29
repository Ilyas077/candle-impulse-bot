import time
import base64
import requests
import pandas as pd

SYMBOLS_24 = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "TRXUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT",
    "BCHUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT", "XLMUSDT", "HBARUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "NEARUSDT", "INJUSDT", "SUIUSDT"
)

DEPOSIT = 10000.0
RISK_PCT = 0.25             # $25 риск на сделку (Hash Hedge)
HOLIDAYS = ((12, 25), (1, 1))

BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def download_year_1h(symbol: str) -> pd.DataFrame:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - 365 * 24 * 3600 * 1000
    all_rows = []
    cur_start = start_ms

    while cur_start < end_ms:
        try:
            r = requests.get(
                BINANCE_URL,
                params={"symbol": symbol, "interval": "1h", "startTime": cur_start, "limit": 1000},
                timeout=15
            ).json()
            if not isinstance(r, list) or len(r) == 0:
                break
            for item in r:
                it = iter(item)
                all_rows.append((
                    int(next(it)),
                    float(next(it)),
                    float(next(it)),
                    float(next(it)),
                    float(next(it)),
                    float(next(it))
                ))
            cur_start = all_rows[-1][0] + 3600_000
            time.sleep(0.04)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 1000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["date"] = df["dt"].dt.date

    c = df["close"]
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    sig_line = macd_line.ewm(span=9, adjust=False).mean()
    df["hist"] = macd_line - sig_line
    df["ema200"] = c.ewm(span=200, adjust=False).mean()

    h, l = df["high"], df["low"]
    tr = pd.concat((h - l, (h - c.shift()).abs(), (l - c.shift()).abs()), axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    df["swing_low_12"] = l.rolling(12).min()
    df["swing_high_12"] = h.rolling(12).max()

    return df.dropna().reset_index(drop=True)
def run_rr_compare():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== СРАВНЕНИЕ RR 1:2, 1:3 И 1:4 | MACD ZERO-CROSS + 12H SL (24 МОНЕТЫ, 365 ДНЕЙ) ===", flush=True)

    data_map = {}
    for sym in SYMBOLS_24:
        df = download_year_1h(sym)
        if not df.empty:
            data_map[sym] = df

    for rr in (2.0, 3.0, 4.0):
        coin_stats = []
        all_events = []

        for sym, df in data_map.items():
            closes = df["close"].values
            highs = df["high"].values
            lows = df["low"].values
            hists = df["hist"].values
            emas = df["ema200"].values
            atrs = df["atr"].values
            s_lows = df["swing_low_12"].values
            s_highs = df["swing_high_12"].values
            ts_arr = df["ts"].values
            dates = df["date"].values

            in_trade = False
            side, sl, tp = None, 0.0, 0.0
            ent_date = None
            c_r = 0.0
            c_tr = 0

            for i in range(5, len(df)):
                h, l, c = highs[i], lows[i], closes[i]
                if in_trade:
                    if side == "LONG":
                        if l <= sl:
                            c_r -= 1.05; all_events.append((int(ts_arr[i]), ent_date, -1.05)); in_trade = False
                        elif h >= tp:
                            c_r += (rr - 0.05); all_events.append((int(ts_arr[i]), ent_date, rr - 0.05)); in_trade = False
                    else:
                        if h >= sl:
                            c_r -= 1.05; all_events.append((int(ts_arr[i]), ent_date, -1.05)); in_trade = False
                        elif l <= tp:
                            c_r += (rr - 0.05); all_events.append((int(ts_arr[i]), ent_date, rr - 0.05)); in_trade = False
                    continue

                d = dates[i]
                if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
                    continue
                atr = atrs[i]
                if atr <= 0 or abs(hists[i]) < atr * 0.05:
                    continue

                if (hists[i] > hists[i-1] > 0) and (hists[i-2] <= 0) and (c > emas[i]):
                    sl_c = s_lows[i] - atr * 0.3
                    risk = c - sl_c
                    if risk > 0 and (risk / c) <= 0.08:
                        in_trade, side, sl, tp, ent_date = True, "LONG", sl_c, c + risk * rr, d
                        c_tr += 1
                elif (hists[i] < hists[i-1] < 0) and (hists[i-2] >= 0) and (c < emas[i]):
                    sl_c = s_highs[i] + atr * 0.3
                    risk = sl_c - c
                    if risk > 0 and (risk / c) <= 0.08:
                        in_trade, side, sl, tp, ent_date = True, "SHORT", sl_c, c - risk * rr, d
                        c_tr += 1

            coin_stats.append((round(c_r, 1), sym, c_tr))

        coin_stats.sort(reverse=True)
        top6 = coin_stats[:6]
        top6_r = round(sum(x[0] for x in top6), 1)
        top6_str = ", ".join(f"{s}({r:+}R)" for r, s, _ in top6)

        all_events.sort(key=lambda x: x[0])
        tot_cnt = len(all_events)
        wins = sum(1 for _, _, r in all_events if r > 0)
        wr = round((wins / tot_cnt) * 100.0, 1) if tot_cnt > 0 else 0.0
        tot_r = round(sum(r for _, _, r in all_events), 1)

        print(f"\n--- ТЕЙК-ПРОФИТ 1:{rr} (РИСК ${risk_usd}) ---", flush=True)
        print(f"• Все 24 монеты: {tot_cnt} сд. | WR: {wr}% | Итог: {tot_r:+}R ({round(tot_r*risk_usd, 1):+}$)", flush=True)
        print(f"• ТОП-6 лидеров: {top6_r:+}R ({round(top6_r*risk_usd, 1):+}$) -> {top6_str}", flush=True)

if __name__ == "__main__":
    run_rr_compare()
