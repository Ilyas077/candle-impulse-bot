import time
import base64
import requests
import pandas as pd
from datetime import datetime, timezone

SYMBOLS = (
    "BNBUSDT", "SOLUSDT", "UNIUSDT", "AAVEUSDT",
    "BTCUSDT", "ETHUSDT", "XRPUSDT", "SUIUSDT",
    "LINKUSDT", "ENAUSDT", "LDOUSDT", "DOGEUSDT"
)

DEPOSIT = 10000.0
RISK_PCT = 0.25             # $25 риск на сделку (Hash Hedge)
RR_RATIO = 4.0              # Победитель турнира (#1): тейк 1:4 (+$100)
HOLIDAYS = ((12, 25), (1, 1))

BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def download_2025_1h(symbol: str) -> pd.DataFrame:
    """Скачивает часовые свечи за весь 2025 год (с прогревом EMA 200 с середины декабря 2024)."""
    start_ms = int(datetime(2024, 12, 18, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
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

    return df[df["year"] == 2025].dropna().reset_index(drop=True)
def backtest_2025_macd(df: pd.DataFrame):
    closes = df["close"].values
    highs = df["high"].values
    lows = df["low"].values
    hists = df["hist"].values
    emas = df["ema200"].values
    atrs = df["atr"].values
    s_lows = df["swing_low_12"].values
    s_highs = df["swing_high_12"].values
    dates = df["date"].values
    months = df["month"].values

    trades_log = []
    in_trade = False
    side, sl, tp = None, 0.0, 0.0
    trade_month = 1

    for i in range(5, len(df)):
        h, l, c = highs[i], lows[i], closes[i]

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
                trade_month = int(months[i])
        elif bear:
            sl_cand = s_highs[i] + atr * 0.3
            risk = sl_cand - c
            if risk > 0 and (risk / c) <= 0.08:
                in_trade, side, sl, tp = True, "SHORT", sl_cand, c - risk * RR_RATIO
                trade_month = int(months[i])

    return trades_log

def run_2025_macd_audit():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ПРОВЕРКА ЧЕМПИОНА MACD (#1) ЗА ВЕСЬ 2025 ГОД | РИСК ${risk_usd} | RR 1:{RR_RATIO} ===", flush=True)

    tot_tr, tot_wins, tot_r = 0, 0, 0.0
    monthly_usd = {m: 0.0 for m in range(1, 13)}

    for sym in SYMBOLS:
        df = download_2025_1h(sym)
        if df.empty:
            continue
        logs = backtest_2025_macd(df)
        cnt = len(logs)
        wins = sum(1 for _, r in logs if r > 0)
        net_r = sum(r for _, r in logs)
        for m, r in logs:
            monthly_usd[m] += r * risk_usd

        tot_tr += cnt
        tot_wins += wins
        tot_r += net_r
        wr = round((wins / cnt) * 100.0, 1) if cnt > 0 else 0.0
        print(f"{sym:9s} | Сделок: {cnt:3d} | WR: {wr:4.1f}% | Итог 2025: {round(net_r, 1):+6.1f}R ({round(net_r * risk_usd, 1):+}$)", flush=True)

    tot_wr = round((tot_wins / tot_tr) * 100.0, 1) if tot_tr > 0 else 0.0
    tot_usd = round(tot_r * risk_usd, 1)
    print(f"\nИТОГО ЗА 2025 ГОД: {tot_tr} сд. | WR: {tot_wr}% | Прибыль: {round(tot_r, 1):+}R ({tot_usd:+}$)", flush=True)
    m_names = ("Янв", "Фев", "Мар", "Апр", "Май", "Июн", "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек")
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_usd[m], 0):+.0f}$" for m in range(1, 7)), flush=True)
    print(" | ".join(f"{m_names[m-1]}: {round(monthly_usd[m], 0):+.0f}$" for m in range(7, 13)), flush=True)

if __name__ == "__main__":
    run_2025_macd_audit()
