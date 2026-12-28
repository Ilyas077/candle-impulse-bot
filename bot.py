import time
import base64
import requests
import pandas as pd
import numpy as np
from datetime import datetime, timezone

DEPOSIT = 10000.0
RISK_PCT = 0.25                 # $25 риск на сделку (Hash Hedge)
MAX_SIGNALS_PER_SESSION = 3     # Максимум 3 объединённых сигнала за сессию
MIN_SL_PCT = 0.45
MAX_SL_PCT = 1.60
HOLIDAYS = ((12, 25), (1, 1))

# Пул из 12 самых ликвидных монет для единой системы
SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
    "XRPUSDT", "SUIUSDT", "LINKUSDT", "UNIUSDT",
    "AAVEUSDT", "ENAUSDT", "LDOUSDT", "LTCUSDT"
)

BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def download_2years_15m(symbol: str) -> pd.DataFrame:
    """Скачивает свечи 15M за 2025 и 2026 годы (с 20.12.2024 по сегодня)."""
    start_ms = int(datetime(2024, 12, 20, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(time.time() * 1000)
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
                ts_val = int(next(it))
                if ts_val >= end_ms:
                    break
                all_rows.append((
                    ts_val,
                    float(next(it)),
                    float(next(it)),
                    float(next(it)),
                    float(next(it)),
                    float(next(it))
                ))
            if not all_rows or all_rows[-1][0] + 900_000 <= cur_start:
                break
            cur_start = all_rows[-1][0] + 900_000
            time.sleep(0.04)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 5000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)

    # 1. Старший слой 4H (через 16 свечей 15M = 4 часа)
    df["ema21_4h"] = df["close"].ewm(span=21 * 16, adjust=False).mean()

    # 2. Средний слой 1H (через 4 свечи 15M = 1 час)
    df["ema13_1h"] = df["close"].ewm(span=13 * 4, adjust=False).mean()
    df["ema100_1h"] = df["close"].ewm(span=100 * 4, adjust=False).mean()

    h1, l1, c1 = df["high"].rolling(4).max(), df["low"].rolling(4).min(), df["close"]
    tr1 = pd.concat((h1 - l1, (h1 - c1.shift(4)).abs(), (l1 - c1.shift(4)).abs()), axis=1).max(axis=1)
    atr1 = tr1.ewm(alpha=1/(14*4), adjust=False).mean()
    up1, dn1 = h1.diff(4), -l1.diff(4)
    pdi = 100 * pd.Series(np.where((up1 > dn1) & (up1 > 0), up1, 0.0)).ewm(alpha=1/(14*4), adjust=False).mean() / atr1.replace(0, 1e-9)
    mdi = 100 * pd.Series(np.where((dn1 > up1) & (dn1 > 0), dn1, 0.0)).ewm(alpha=1/(14*4), adjust=False).mean() / atr1.replace(0, 1e-9)
    df["adx_1h"] = (100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, 1e-9)).ewm(alpha=1/(14*4), adjust=False).mean()

    # 3. Младший слой 15M
    df["vol_sma"] = df["vol"].rolling(20).mean()
    df["year"] = df["dt"].dt.year
    df["date"] = df["dt"].dt.date
    df["hour"] = df["dt"].dt.hour
    return df[df["year"].isin((2025, 2026))].dropna().reset_index(drop=True)
def sim_unified_day(day_df: pd.DataFrame, base_s: int, base_e: int, tr_s: int, tr_e: int):
    base_box = day_df[(day_df["hour"] >= base_s) & (day_df["hour"] < base_e)]
    tr_box = day_df[(day_df["hour"] >= tr_s) & (day_df["hour"] < tr_e + 6)]
    if len(base_box) < 20 or len(tr_box) < 10:
        return None

    b_high, b_low = float(base_box["high"].max()), float(base_box["low"].min())
    rng_pct = ((b_high - b_low) / b_low) * 100.0
    if not (0.5 <= rng_pct <= 4.2):
        return None

    trade = None
    swept_h, swept_l = False, False
    entry_ts = 0
    entry_vol_ratio = 0.0

    for _, row in tr_box.iterrows():
        h, l, c, o = float(row["high"]), float(row["low"]), float(row["close"]), float(row["open"])
        hr = int(row["hour"])
        ts = int(row["ts"])

        if trade is not None:
            side, entry, sl, tp, rr_used = trade
            if side == "LONG":
                if l <= sl: return (entry_ts, entry_vol_ratio, -1.0)
                elif h >= tp: return (entry_ts, entry_vol_ratio, rr_used)
            else:
                if h >= sl: return (entry_ts, entry_vol_ratio, -1.0)
                elif l <= tp: return (entry_ts, entry_vol_ratio, rr_used)
            continue

        if hr >= tr_e:
            break

        # Проверка 1 (Слой 4H): защита от перегретого рынка (> 4.5% от 4H EMA 21)
        e21_4h = float(row["ema21_4h"])
        if abs(c - e21_4h) / e21_4h > 0.045:
            continue

        # Проверка 2 (Слой 1H Арбитр): определяет режим рынка (Тренд или Флэт)
        adx_1h = float(row["adx_1h"])
        e13_1h = float(row["ema13_1h"])
        e100_1h = float(row["ema100_1h"])

        is_strong_bull = (adx_1h >= 24.0) and (e13_1h > e100_1h) and (c > e100_1h)
        is_strong_bear = (adx_1h >= 24.0) and (e13_1h < e100_1h) and (c < e100_1h)
        is_range = (adx_1h < 24.0)

        allow_long = is_range or is_strong_bull
        allow_short = is_range or is_strong_bear

        # На сильном тренде тянем тейк 1:2.5, во флэте забираем быстрый 1:1.8
        rr_target = 2.5 if (is_strong_bull or is_strong_bear) else 1.8

        v_sma = float(row["vol_sma"])
        v_ratio = (float(row["vol"]) / v_sma) if v_sma > 0 else 1.0

        if h > b_high: swept_h = True
        if l < b_low: swept_l = True

        # Проверка 3 (Слой 15M Триггер входа)
        if allow_short and swept_h and c < b_high and c < o and v_ratio >= 1.05:
            sl = b_high * 1.002
            risk = sl - c
            sl_pct = (risk / c) * 100.0
            if risk > 0 and (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
                trade = ("SHORT", c, sl, c - risk * rr_target, rr_target)
                entry_ts = ts
                entry_vol_ratio = v_ratio

        elif allow_long and swept_l and c > b_low and c > o and v_ratio >= 1.05:
            sl = b_low * 0.998
            risk = c - sl
            sl_pct = (risk / c) * 100.0
            if risk > 0 and (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
                trade = ("LONG", c, sl, c + risk * rr_target, rr_target)
                entry_ts = ts
                entry_vol_ratio = v_ratio

    return None

def run_unified_2y_test():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ТЕСТ ЕДИНОГО КОНФЛЮЭНС-БОТА (4H + 1H + 15M) ЗА 2 ГОДА (2025 + 2026) | РИСК ${risk_usd} ===", flush=True)

    coin_days = {}
    dates_by_year = {2025: set(), 2026: set()}

    for sym in SYMBOLS:
        df = download_2years_15m(sym)
        if df.empty:
            continue
        by_d = {}
        for (yr, d), grp in df.groupby(["year", "date"]):
            by_d[d] = grp
            if yr in dates_by_year:
                dates_by_year[yr].add(d)
        coin_days[sym] = by_d
        print(f"{sym}: загружено 2 года истории.", flush=True)

    for yr in (2025, 2026):
        sorted_dates = sorted(list(dates_by_year[yr]))
        equity, peak, max_dd, worst_day = 0.0, 0.0, 0.0, 0.0
        trades, wins = 0, 0

        for d in sorted_dates:
            if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
                continue
            day_pnl = 0.0

            for bs, be, ts_h, te_h in ((0, 7, 7, 11), (7, 13, 13, 17)):
                sigs = []
                for sym in SYMBOLS:
                    day_df = coin_days.get(sym, {}).get(d)
                    if day_df is not None:
                        res = sim_unified_day(day_df, bs, be, ts_h, te_h)
                        if res is not None:
                            sigs.append(res)
                sigs.sort(key=lambda x: (x[0], -x[1]))

                for _, _, r_res in sigs[:MAX_SIGNALS_PER_SESSION]:
                    day_pnl += (r_res - 0.05) * risk_usd
                    trades += 1
                    if r_res > 0:
                        wins += 1

            equity += day_pnl
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
            worst_day = min(worst_day, day_pnl)

        wr = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
        print(f"\n📊 РЕЗУЛЬТАТ ЗА {yr} ГОД (Единая система 4H + 1H + 15M):", flush=True)
        print(f"   Сделок: {trades} | WR: {wr}% | Итог: {round(equity, 1):+}$ ({round(equity/100, 1):+}%) | Худший день: ${round(worst_day, 1)} | Макс. просадка: -${round(max_dd, 1)}", flush=True)

if __name__ == "__main__":
    run_unified_2y_test()
