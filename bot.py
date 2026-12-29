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
RR_RATIO = 4.0              # Тейк-профит 1:4 (+$100)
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
def collect_coin_trades(sym: str, df: pd.DataFrame) -> list:
    """Возвращает список сделок: (entry_ts, exit_ts, date, r_net, strength)"""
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

    trades = []
    in_trade = False
    side, sl, tp = None, 0.0, 0.0
    ent_ts, ent_date, strength = 0, None, 0.0

    for i in range(5, len(df)):
        h, l, c = highs[i], lows[i], closes[i]

        if in_trade:
            if side == "LONG":
                if l <= sl:
                    trades.append((ent_ts, int(ts_arr[i]), ent_date, -1.05, strength))
                    in_trade = False
                elif h >= tp:
                    trades.append((ent_ts, int(ts_arr[i]), ent_date, RR_RATIO - 0.05, strength))
                    in_trade = False
            else:
                if h >= sl:
                    trades.append((ent_ts, int(ts_arr[i]), ent_date, -1.05, strength))
                    in_trade = False
                elif l <= tp:
                    trades.append((ent_ts, int(ts_arr[i]), ent_date, RR_RATIO - 0.05, strength))
                    in_trade = False
            continue

        d = dates[i]
        if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
            continue

        atr = atrs[i]
        if atr <= 0 or abs(hists[i]) < atr * 0.05:
            continue

        bull = (hists[i] > hists[i-1] > 0) and (hists[i-2] <= 0) and (c > emas[i])
        bear = (hists[i] < hists[i-1] < 0) and (hists[i-2] >= 0) and (c < emas[i])

        if bull:
            sl_cand = s_lows[i] - atr * 0.3
            risk = c - sl_cand
            if risk > 0 and (risk / c) <= 0.08:
                in_trade, side, sl, tp = True, "LONG", sl_cand, c + risk * RR_RATIO
                ent_ts, ent_date = int(ts_arr[i]), d
                strength = abs(hists[i]) / atr
        elif bear:
            sl_cand = s_highs[i] + atr * 0.3
            risk = sl_cand - c
            if risk > 0 and (risk / c) <= 0.08:
                in_trade, side, sl, tp = True, "SHORT", sl_cand, c - risk * RR_RATIO
                ent_ts, ent_date = int(ts_arr[i]), d
                strength = abs(hists[i]) / atr

    return trades

def simulate_portfolio(all_trades: list, max_per_hour: int, risk_usd: float, title: str):
    # Сортируем по времени входа и силе импульса
    sorted_tr = sorted(all_trades, key=lambda x: (x[0], -x[4]))
    hour_counts = {}
    daily_pnl = {}
    accepted = []

    for ent_ts, ext_ts, d, r_net, strength in sorted_tr:
        if max_per_hour > 0 and hour_counts.get(ent_ts, 0) >= max_per_hour:
            continue
        hour_counts[ent_ts] = hour_counts.get(ent_ts, 0) + 1
        accepted.append((ext_ts, r_net))
        daily_pnl[d] = daily_pnl.get(d, 0.0) + r_net * risk_usd

    accepted.sort(key=lambda x: x[0])
    eq, peak, max_dd = 0.0, 0.0, 0.0
    for _, r_net in accepted:
        eq += r_net * risk_usd
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    worst_day = min(daily_pnl.values()) if daily_pnl else 0.0
    tot_cnt = len(accepted)
    wins = sum(1 for _, r in accepted if r > 0)
    wr = round((wins / tot_cnt) * 100.0, 1) if tot_cnt > 0 else 0.0

    print(f"\n{title}", flush=True)
    print(f"   Сделок за год: {tot_cnt} (~{round(tot_cnt/12.0, 1)}/мес) | WR: {wr}%", flush=True)
    print(f"   Чистая прибыль: {round(eq, 1):+}$ ({round(eq/100, 1):+}%) | Худший день: ${round(worst_day, 1)} | Макс. просадка: -${round(max_dd, 1)}", flush=True)

def run_24coins_test():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ТЕСТ ПО 24 ЛИКВИДНЫМ МОНЕТАМ БЕЗ ОТБОРА ЛИДЕРОВ (365 ДНЕЙ | РИСК ${risk_usd}) ===", flush=True)

    all_trades = []
    plus_cnt = 0

    for sym in SYMBOLS_24:
        df = download_year_1h(sym)
        if df.empty:
            continue
        tr = collect_coin_trades(sym, df)
        all_trades.extend(tr)
        s_r = round(sum(x[3] for x in tr), 1)
        if s_r > 0:
            plus_cnt += 1
        print(f"{sym:9s} | {len(tr):2d} сд. | Итог: {s_r:+6.1f}R ({round(s_r * risk_usd, 1):+}$)", flush=True)

    print(f"\nИз 24 монет закрыли год в плюсе: {plus_cnt} монет.", flush=True)
    simulate_portfolio(all_trades, max_per_hour=0, risk_usd=risk_usd, title="1. ВСЕ СИГНАЛЫ ПОДРЯД (без ограничений по 24 монетам):")
    simulate_portfolio(all_trades, max_per_hour=2, risk_usd=risk_usd, title="2. С ЗАЩИТОЙ ПРОП-СЧЁТА (не более 2 сигналов в час):")

if __name__ == "__main__":
    run_24coins_test()
