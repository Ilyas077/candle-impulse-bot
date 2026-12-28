import time
import base64
import requests
import pandas as pd
import numpy as np
from datetime import datetime, timezone

# 7 лидеров тренд-бота (из macd-ichimoku-bot)
SYMBOLS = (
    "XRPUSDT", "UNIUSDT", "BTCUSDT", "LINKUSDT",
    "ETHUSDT", "SUIUSDT", "AAVEUSDT"
)

DEPOSIT = 10000.0
RISK_PCT = 0.25             # $25 риск на сделку
RR_RATIO = 5.0              # Тейк-профит 1:5 (+$125)
EMA_FAST = 13
EMA_TREND = 100
MIN_ADX = 20.0
HOLIDAYS = ((12, 25), (1, 1))

BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def download_2025_1h(symbol: str) -> pd.DataFrame:
    """Скачивает часовые свечи за весь 2025 год (с прогревом EMA 100 с конца 2024)."""
    start_ms = int(datetime(2024, 12, 20, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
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
            if not all_rows or all_rows[-1][0] + 3600_000 <= cur_start:
                break
            cur_start = all_rows[-1][0] + 3600_000
            time.sleep(0.05)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 1000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["year"] = df["dt"].dt.year
    df["month"] = df["dt"].dt.month
    df["date"] = df["dt"].dt.date

    df["ema13"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["ema100"] = df["close"].ewm(span=EMA_TREND, adjust=False).mean()

    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat((h - l, (h - c.shift()).abs(), (l - c.shift()).abs()), axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    up, dn = h.diff(), -l.diff()
    pdi = 100 * pd.Series(np.where((up > dn) & (up > 0), up, 0.0)).ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, 1e-9)
    mdi = 100 * pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0)).ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, 1e-9)
    df["adx"] = (100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, 1e-9)).ewm(alpha=1/14, adjust=False).mean()

    return df[df["year"] == 2025].dropna().reset_index(drop=True)
def backtest_2025_pullback(df: pd.DataFrame):
    closes = list(df["close"])
    opens = list(df["open"])
    highs = list(df["high"])
    lows = list(df["low"])
    emas = list(df["ema13"])
    e100s = list(df["ema100"])
    adxs = list(df["adx"])
    atrs = list(df["atr"])
    dates = list(df["date"])
    months = list(df["month"])

    trades_log = []  # (month, r_net)
    in_trade = False
    side, entry, sl, tp = None, 0.0, 0.0, 0.0
    trade_month = 1
    pending_side = None
    pending_expire = -1

    for i in range(5, len(df)):
        h, l, c, o = highs[i], lows[i], closes[i], opens[i]
        ema = emas[i]
        atr = atrs[i]
        d = dates[i]

        if in_trade:
            if side == "LONG":
                if l <= sl:
                    trades_log.append((trade_month, -1.05))
                    in_trade = False
                elif h >= tp:
                    trades_log.append((trade_month, RR_RATIO - 0.05))
                    in_trade = False
            else:
                if h >= sl:
                    trades_log.append((trade_month, -1.05))
                    in_trade = False
                elif l <= tp:
                    trades_log.append((trade_month, RR_RATIO - 0.05))
                    in_trade = False
            continue

        if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
            pending_side = None
            continue

        if pending_side is not None:
            if i > pending_expire:
                pending_side = None
            elif pending_side == "LONG":
                if l <= ema * 1.002 and c > ema and c > o and atr > 0:
                    in_trade, side, entry = True, "LONG", c
                    trade_month = months[i]
                    risk = atr * 2.0
                    sl = entry - risk
                    tp = entry + risk * RR_RATIO
                    pending_side = None
                    continue
            elif pending_side == "SHORT":
                if h >= ema * 0.998 and c < ema and c < o and atr > 0:
                    in_trade, side, entry = True, "SHORT", c
                    trade_month = months[i]
                    risk = atr * 2.0
                    sl = entry + risk
                    tp = entry - risk * RR_RATIO
                    pending_side = None
                    continue

        if adxs[i] < MIN_ADX:
            continue

        bull_run = (
            (closes[i] > emas[i]) and (closes[i-1] > emas[i-1]) and (closes[i-2] > emas[i-2])
            and (closes[i] > opens[i]) and (closes[i-1] > opens[i-1])
            and (closes[i-3] <= emas[i-3])
            and (emas[i] > emas[i-1] > emas[i-2])
            and (c > e100s[i])
        )
        bear_run = (
            (closes[i] < emas[i]) and (closes[i-1] < emas[i-1]) and (closes[i-2] < emas[i-2])
            and (closes[i] < opens[i]) and (closes[i-1] < opens[i-1])
            and (closes[i-3] >= emas[i-3])
            and (emas[i] < emas[i-1] < emas[i-2])
            and (c < e100s[i])
        )

        if bull_run:
            pending_side = "LONG"
            pending_expire = i + 5
        elif bear_run:
            pending_side = "SHORT"
            pending_expire = i + 5

    return trades_log

def run_2025_trend_audit():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ПРОВЕРКА ТРЕНД-БОТА (EMA 13 PULLBACK | RR 1:5) ЗА ВЕСЬ 2025 ГОД | РИСК ${risk_usd} ===", flush=True)

    total_tr = 0
    total_wins = 0
    total_r = 0.0
    monthly_usd = {m: 0.0 for m in range(1, 13)}

    for sym in SYMBOLS:
        df = download_2025_1h(sym)
        if df.empty:
            continue
        logs = backtest_2025_pullback(df)
        cnt = len(logs)
        wins = sum(1 for _, r in logs if r > 0)
        net_r = sum(r for _, r in logs)
        for m, r in logs:
            monthly_usd[m] += r * risk_usd

        total_tr += cnt
        total_wins += wins
        total_r += net_r
        wr = round((wins / cnt) * 100.0, 1) if cnt > 0 else 0.0
        print(f"{sym:9s} | Сделок: {cnt:3d} | WR: {wr:4.1f}% | Итог 2025: {round(net_r, 1):+6.1f}R ({round(net_r * risk_usd, 1):+}$)", flush=True)

    tot_wr = round((total_wins / total_tr) * 100.0, 1) if total_tr > 0 else 0.0
    tot_usd = round(total_r * risk_usd, 1)
    print(f"\nИТОГО ЗА 2025 ГОД ПО 7 ЛИДЕРАМ: {total_tr} сд. | WR: {tot_wr}% | Прибыль: {round(total_r, 1):+}R ({tot_usd:+}$)", flush=True)
    m_names = ("Янв", "Фев", "Мар", "Апр", "Май", "Июн", "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек")
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_usd[m], 0):+.0f}$" for m in range(1, 7)), flush=True)
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_usd[m], 0):+.0f}$" for m in range(7, 13)), flush=True)

if __name__ == "__main__":
    run_2025_trend_audit()
