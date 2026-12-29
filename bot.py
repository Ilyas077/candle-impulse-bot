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

def download_year_15m(symbol: str) -> pd.DataFrame:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - 365 * 24 * 3600 * 1000
    all_rows = []
    cur_start = start_ms

    while cur_start < end_ms:
        try:
            r = requests.get(
                BINANCE_URL,
                params={"symbol": symbol, "interval": "15m", "startTime": cur_start, "limit": 1000},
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
            cur_start = all_rows[-1][0] + 900_000
            time.sleep(0.04)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 2000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["date"] = df["dt"].dt.date

    # Минимум и максимум за последние 4 часа (16 свечей по 15m)
    df["low_4h"] = df["low"].rolling(16).min()
    df["high_4h"] = df["high"].rolling(16).max()
    df["vol_sma"] = df["vol"].rolling(20).mean()

    return df.dropna().reset_index(drop=True)
def collect_pump_shorts(df: pd.DataFrame, min_pump_pct: float, rr: float) -> list:
    """Ищет памп >= min_pump_pct за 4 часа + разворотную медвежью свечу со стопом выше пика пампа."""
    opens = df["open"].values
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values
    vols = df["vol"].values
    v_smas = df["vol_sma"].values
    l4h = df["low_4h"].values
    h4h = df["high_4h"].values
    ts_arr = df["ts"].values
    dates = df["date"].values

    trades = []
    in_trade = False
    sl, tp = 0.0, 0.0
    ent_ts, ent_date, pump_strength = 0, None, 0.0
    last_entry_i = -999

    for i in range(20, len(df)):
        h, l, c, o = highs[i], lows[i], closes[i], opens[i]

        if in_trade:
            if h >= sl:
                trades.append((ent_ts, int(ts_arr[i]), ent_date, -1.05, pump_strength))
                in_trade = False
            elif l <= tp:
                trades.append((ent_ts, int(ts_arr[i]), ent_date, rr - 0.05, pump_strength))
                in_trade = False
            continue

        d = dates[i]
        if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
            continue

        if i - last_entry_i < 24:  # Не чаще 1 входа в 6 часов на монету
            continue

        # 1. За последние 4 часа монета взлетела минимум на min_pump_pct%
        pump_pct = ((h4h[i] - l4h[i]) / l4h[i]) * 100.0
        if pump_pct < min_pump_pct:
            continue

        # 2. Цена находится в верхней трети пампа, но текущая свеча красная (слабость покупателей)
        # и либо сняла максимум предыдущей свечи с откатом, либо имеет повышенный объём разгрузки
        is_red = (c < o) and (c < closes[i - 1])
        near_top = (h4h[i] - c) / h4h[i] <= 0.025
        vol_ok = vols[i] >= v_smas[i] * 1.1

        if is_red and near_top and vol_ok:
            sl_cand = h4h[i] * 1.003  # Стоп выше абсолютного пика пампа + 0.3%
            risk = sl_cand - c
            sl_pct = (risk / c) * 100.0
            # Фильтр адекватного стопа (от 0.6% до 3.5%)
            if 0.6 <= sl_pct <= 3.5:
                in_trade = True
                sl = sl_cand
                tp = c - risk * rr
                ent_ts, ent_date = int(ts_arr[i]), d
                pump_strength = pump_pct
                last_entry_i = i

    return trades

def eval_portfolio(all_trades: list, max_per_day: int, risk_usd: float):
    sorted_tr = sorted(all_trades, key=lambda x: (x[0], -x[4]))
    day_counts = {}
    daily_pnl = {}
    accepted = []

    for ent_ts, ext_ts, d, r_net, p_str in sorted_tr:
        if max_per_day > 0 and day_counts.get(d, 0) >= max_per_day:
            continue
        day_counts[d] = day_counts.get(d, 0) + 1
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
    return tot_cnt, wr, round(eq, 1), round(worst_day, 1), round(max_dd, 1)

def run_pump_short_test():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ТЕСТ: ТОЛЬКО SHORT ПОСЛЕ СИЛЬНОГО ПАМПА ПО 24 МОНЕТАМ (365 ДНЕЙ | РИСК ${risk_usd}) ===", flush=True)

    data_map = {}
    for sym in SYMBOLS_24:
        df = download_year_15m(sym)
        if not df.empty:
            data_map[sym] = df

    for min_pump in (4.0, 6.0, 8.0):
        print(f"\n--- ПОРОГ ПАМПА ЗА 4 ЧАСА >= +{min_pump}% ---", flush=True)
        for rr in (2.0, 2.5, 3.0):
            all_tr = []
            for sym, df in data_map.items():
                all_tr.extend(collect_pump_shorts(df, min_pump_pct=min_pump, rr=rr))

            cnt, wr, eq, wd, mdd = eval_portfolio(all_tr, max_per_day=4, risk_usd=risk_usd)
            print(f"RR 1:{rr} (до 4 шортов/день) | Сд.: {cnt:3d} ({round(cnt/12, 1)}/мес) | WR: {wr:4.1f}% | Итог: {eq:+7.1f}$ | Худш. день: {wd}$ | Макс. просадка: -{mdd}$", flush=True)

if __name__ == "__main__":
    run_pump_short_test()
