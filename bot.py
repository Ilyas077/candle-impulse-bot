import time
import base64
import requests
import pandas as pd
import numpy as np

SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
    "XRPUSDT", "SUIUSDT", "LINKUSDT", "UNIUSDT",
    "AAVEUSDT", "ENAUSDT", "LDOUSDT", "DOGEUSDT"
)

DEPOSIT = 10000.0
RISK_PCT = 0.25             # $25 риск на сделку (объём автоматически пересчитывается под широкий стоп)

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
            time.sleep(0.05)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 1000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)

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

    # Локальные структурные минимумы и максимумы за последние 12 и 24 часа
    df["swing_low_12"] = l.rolling(12).min()
    df["swing_high_12"] = h.rolling(12).max()
    df["swing_low_24"] = l.rolling(24).min()
    df["swing_high_24"] = h.rolling(24).max()

    return df.dropna().reset_index(drop=True)
def backtest_macd_swing_sl(df: pd.DataFrame, mode: str, slope_bars: int, min_hist_ratio: float, use_ema200: bool, swing_win: int, rr: float):
    closes = df["close"].values
    highs = df["high"].values
    lows = df["low"].values
    hists = df["hist"].values
    emas = df["ema200"].values
    atrs = df["atr"].values
    s_lows = df[f"swing_low_{swing_win}"].values
    s_highs = df[f"swing_high_{swing_win}"].values

    results = []
    in_trade = False
    side, sl, tp = None, 0.0, 0.0

    for i in range(5, len(df)):
        h, l, c = highs[i], lows[i], closes[i]

        if in_trade:
            if side == "LONG":
                if l <= sl:
                    results.append(-1.05)
                    in_trade = False
                elif h >= tp:
                    results.append(rr - 0.05)
                    in_trade = False
            else:
                if h >= sl:
                    results.append(-1.05)
                    in_trade = False
                elif l <= tp:
                    results.append(rr - 0.05)
                    in_trade = False
            continue

        atr = atrs[i]
        if atr <= 0:
            continue

        if abs(hists[i]) < atr * min_hist_ratio:
            continue

        if mode == "ZERO_CROSS":
            if slope_bars == 2:
                bull = (hists[i] > hists[i-1] > 0) and (hists[i-2] <= 0)
                bear = (hists[i] < hists[i-1] < 0) and (hists[i-2] >= 0)
            else:
                bull = (hists[i] > hists[i-1] > hists[i-2] > 0) and (hists[i-3] <= 0)
                bear = (hists[i] < hists[i-1] < hists[i-2] < 0) and (hists[i-3] >= 0)
        else:
            if slope_bars == 2:
                bull = (hists[i] > 0) and (hists[i-1] > 0) and ((hists[i] - hists[i-1]) > (hists[i-1] - hists[i-2])) and (hists[i-1] > hists[i-2])
                bear = (hists[i] < 0) and (hists[i-1] < 0) and ((hists[i] - hists[i-1]) < (hists[i-1] - hists[i-2])) and (hists[i-1] < hists[i-2])
            else:
                bull = (hists[i] > hists[i-1] > hists[i-2] > 0) and ((hists[i] - hists[i-1]) > (hists[i-1] - hists[i-2]))
                bear = (hists[i] < hists[i-1] < hists[i-2] < 0) and ((hists[i] - hists[i-1]) < (hists[i-1] - hists[i-2]))

        if bull and (not use_ema200 or c > emas[i]):
            # Стоп дальше структурного минимума за 12/24 часа + буфер 0.3 ATR
            sl_cand = s_lows[i] - atr * 0.3
            risk = c - sl_cand
            if risk > 0 and (risk / c) <= 0.08:
                in_trade, side, sl, tp = True, "LONG", sl_cand, c + risk * rr
        elif bear and (not use_ema200 or c < emas[i]):
            # Стоп дальше структурного максимума за 12/24 часа + буфер 0.3 ATR
            sl_cand = s_highs[i] + atr * 0.3
            risk = sl_cand - c
            if risk > 0 and (risk / c) <= 0.08:
                in_trade, side, sl, tp = True, "SHORT", sl_cand, c - risk * rr

    total = len(results)
    if total < 12:
        return 0, 0.0, -999.0
    wins = sum(1 for r in results if r > 0)
    wr = round((wins / total) * 100.0, 1)
    net_r = round(sum(results), 1)
    return total, wr, net_r

def run_macd_swing_tournament():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ТУРНИР MACD + НАКЛОН СО СТОПОМ ЗА ЭКСТРЕМУМОМ ВОЛНЫ (1H | 365 ДНЕЙ | РИСК ${risk_usd}) ===", flush=True)

    data_map = {}
    for sym in SYMBOLS:
        df = download_year_1h(sym)
        if not df.empty:
            data_map[sym] = df

    leaderboard = []

    for mode in ("ZERO_CROSS", "ACCEL"):
        for slope_bars in (2, 3):
            for min_hr in (0.05, 0.12, 0.20):
                for use_ema in (True, False):
                    for sw_win in (12, 24):
                        for rr in (2.0, 3.0, 4.0):
                            tot_r = 0.0
                            tot_tr = 0
                            plus_coins = []

                            for sym, df in data_map.items():
                                cnt, wr, net_r = backtest_macd_swing_sl(df, mode, slope_bars, min_hr, use_ema, sw_win, rr)
                                if cnt >= 12:
                                    tot_r += net_r
                                    tot_tr += cnt
                                    if net_r > 0:
                                        plus_coins.append((net_r, sym, cnt, wr))

                            if tot_tr >= 120:
                                plus_coins.sort(reverse=True)
                                top_s = ", ".join(f"{s}({r:+}R)" for r, s, _, _ in plus_coins[:4])
                                desc = f"{mode} | баров={slope_bars} | шум>{min_hr}ATR | EMA200={use_ema} | SL_экстрем={sw_win}ч | RR=1:{rr}"
                                leaderboard.append((round(tot_r, 1), tot_tr, desc, top_s))

    leaderboard.sort(reverse=True)
    print(f"\nПроверено конфигураций: {len(leaderboard)}. ТОП-10 ЛУЧШИХ НАСТРОЕК ЗА ГОД:\n", flush=True)
    for idx, (net_r, tr, desc, top_s) in enumerate(leaderboard[:10], 1):
        usd = round(net_r * risk_usd, 1)
        print(f"#{idx:2d} | {net_r:+6.1f}R ({usd:+}$) | {tr:4d} сд. | {desc}", flush=True)
        print(f"     Лидеры: {top_s}", flush=True)

if __name__ == "__main__":
    run_macd_swing_tournament()
