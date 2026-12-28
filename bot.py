import time
import base64
import requests
import pandas as pd
from datetime import datetime, timezone

DEPOSIT = 10000.0
RISK_PCT = 0.25                 # $25 риск на сделку
MAX_SIGNALS_PER_SESSION = 3     # До 3 сделок на Европу и 3 на Америку
MIN_SL_PCT = 0.45               # Победивший коридор стопа 0.45% - 1.60%
MAX_SL_PCT = 1.60
HOLIDAYS = ((12, 25), (1, 1))

# Точные настройки твоего основного бота (elliott-sniper-bot)
EU_CONFIG = {
    "ENAUSDT":  (0.8, 4.5, 2.5, False, False),
    "BNBUSDT":  (0.4, 2.5, 2.5, False, False),
    "SUIUSDT":  (0.6, 3.5, 1.5, False, False),
    "UNIUSDT":  (0.6, 3.5, 2.0, False, True),
    "AAVEUSDT": (0.8, 4.5, 1.5, False, False),
    "ETHUSDT":  (0.8, 4.5, 2.5, True,  False),
    "LDOUSDT":  (0.6, 3.5, 2.0, False, True),
    "ICPUSDT":  (0.6, 3.5, 2.5, True,  False),
    "INJUSDT":  (0.6, 3.5, 2.5, False, True),
    "SOLUSDT":  (0.8, 4.5, 1.5, True,  False),
    "BTCUSDT":  (0.8, 4.5, 1.5, True,  False),
    "JTOUSDT":  (0.6, 3.5, 1.5, False, True),
}

US_CONFIG = {
    "LDOUSDT":  (0.4, 2.5, 2.5, False, True),
    "ZECUSDT":  (0.8, 4.5, 2.5, False, True),
    "JTOUSDT":  (0.6, 3.5, 2.0, True,  False),
    "SOLUSDT":  (0.4, 2.5, 1.5, True,  True),
    "LTCUSDT":  (0.4, 2.5, 2.5, True,  True),
    "TIAUSDT":  (0.6, 3.5, 2.0, False, True),
    "DASHUSDT": (0.8, 4.5, 1.5, True,  False),
    "JUPUSDT":  (0.8, 4.5, 2.0, True,  True),
    "SUIUSDT":  (0.4, 2.5, 2.5, True,  True),
    "TAOUSDT":  (0.8, 4.5, 2.5, True,  True),
    "ICPUSDT":  (0.4, 2.5, 2.0, True,  False),
}

ALL_SYMBOLS = sorted(list(set(list(EU_CONFIG.keys()) + list(US_CONFIG.keys()))))
BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def download_2025_15m(symbol: str) -> pd.DataFrame:
    """Скачивает свечи 15M строго за 2025 год (с 25.12.2024 для прогрева EMA 200 по 31.12.2025)."""
    start_ms = int(datetime(2024, 12, 25, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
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
            time.sleep(0.05)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 2000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["year"] = df["dt"].dt.year
    df["month"] = df["dt"].dt.month
    df["date"] = df["dt"].dt.date
    df["hour"] = df["dt"].dt.hour
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
    df["vol_sma"] = df["vol"].rolling(20).mean()
    return df[df["year"] == 2025].dropna().reset_index(drop=True)
def sim_day_2025(day_df: pd.DataFrame, cfg: tuple, base_s: int, base_e: int, tr_s: int, tr_e: int):
    min_r, max_r, rr, use_ema, use_vol = cfg
    base_box = day_df[(day_df["hour"] >= base_s) & (day_df["hour"] < base_e)]
    tr_box = day_df[(day_df["hour"] >= tr_s) & (day_df["hour"] < tr_e + 6)]
    if len(base_box) < 20 or len(tr_box) < 10:
        return None

    b_high, b_low = float(base_box["high"].max()), float(base_box["low"].min())
    rng_pct = ((b_high - b_low) / b_low) * 100.0
    if not (min_r <= rng_pct <= max_r):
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
            side, entry, sl, tp = trade
            if side == "LONG":
                if l <= sl: return (entry_ts, entry_vol_ratio, -1.0)
                elif h >= tp: return (entry_ts, entry_vol_ratio, rr)
            else:
                if h >= sl: return (entry_ts, entry_vol_ratio, -1.0)
                elif l <= tp: return (entry_ts, entry_vol_ratio, rr)
            continue

        if hr >= tr_e:
            break

        v_sma = float(row["vol_sma"])
        v_ratio = (float(row["vol"]) / v_sma) if v_sma > 0 else 1.0
        vol_ok = (v_ratio >= 1.1) if use_vol else True
        up_ok = (c > float(row["ema200"])) if use_ema else True
        dn_ok = (c < float(row["ema200"])) if use_ema else True

        if h > b_high: swept_h = True
        if l < b_low: swept_l = True

        if swept_h and c < b_high and c < o and dn_ok and vol_ok:
            sl = b_high * 1.002
            risk = sl - c
            sl_pct = (risk / c) * 100.0
            if risk > 0 and (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
                trade = ("SHORT", c, sl, c - risk * rr)
                entry_ts = ts
                entry_vol_ratio = v_ratio
        elif swept_l and c > b_low and c > o and up_ok and vol_ok:
            sl = b_low * 0.998
            risk = c - sl
            sl_pct = (risk / c) * 100.0
            if risk > 0 and (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
                trade = ("LONG", c, sl, c + risk * rr)
                entry_ts = ts
                entry_vol_ratio = v_ratio
    return None

def run_2025_audit():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ПРОВЕРКА ОСНОВНОГО БОТА ЗА ВЕСЬ 2025 ГОД (HASH HEDGE $10 000 | РИСК ${risk_usd}) ===", flush=True)

    coin_days = {}
    all_dates = set()
    for sym in ALL_SYMBOLS:
        df = download_2025_15m(sym)
        if not df.empty:
            by_d = {d: grp for d, grp in df.groupby("date")}
            coin_days[sym] = by_d
            all_dates.update(by_d.keys())

    sorted_dates = sorted(list(all_dates))
    equity, peak, max_dd, worst_day = 0.0, 0.0, 0.0, 0.0
    worst_date = None
    trades, wins = 0, 0
    monthly_pnl = {m: 0.0 for m in range(1, 13)}

    for d in sorted_dates:
        if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
            continue
        day_pnl = 0.0

        for cfg_map, bs, be, ts_h, te_h in ((EU_CONFIG, 0, 7, 7, 11), (US_CONFIG, 7, 13, 13, 17)):
            sigs = []
            for sym, cfg in cfg_map.items():
                day_df = coin_days.get(sym, {}).get(d)
                if day_df is not None:
                    res = sim_day_2025(day_df, cfg, bs, be, ts_h, te_h)
                    if res is not None:
                        sigs.append(res)
            sigs.sort(key=lambda x: (x[0], -x[1]))

            for _, _, r_res in sigs[:MAX_SIGNALS_PER_SESSION]:
                pnl = (r_res - 0.05) * risk_usd
                day_pnl += pnl
                trades += 1
                if r_res > 0:
                    wins += 1

        equity += day_pnl
        monthly_pnl[d.month] += day_pnl
        if equity > peak:
            peak = equity
        if peak - equity > max_dd:
            max_dd = peak - equity
        if day_pnl < worst_day:
            worst_day = day_pnl
            worst_date = d

    wr = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
    print(f"\nИТОГИ ЗА 2025 ГОД (01.01.2025 - 31.12.2025):", flush=True)
    print(f"• Всего сделок: {trades} | Win Rate: {wr}%", flush=True)
    print(f"• Чистая прибыль за 2025 год: {round(equity, 1):+}$ ({round(equity/100, 1):+}%)", flush=True)
    print(f"• Худший день 2025 года: ${round(worst_day, 1)} ({worst_date}) [Лимит: -$500]", flush=True)
    print(f"• Максимальная просадка 2025 года: -${round(max_dd, 1)} [Лимит: -$1000]", flush=True)
    print("\nРазбивка по месяцам 2025 года ($):", flush=True)
    m_names = ("Янв", "Фев", "Мар", "Апр", "Май", "Июн", "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек")
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_pnl[m], 0):+.0f}$" for m in range(1, 7)), flush=True)
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_pnl[m], 0):+.0f}$" for m in range(7, 13)), flush=True)

if __name__ == "__main__":
    run_2025_audit()
