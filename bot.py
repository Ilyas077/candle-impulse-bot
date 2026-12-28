import time
import base64
import requests
import pandas as pd

SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "SUIUSDT", "LINKUSDT", "UNIUSDT", "AAVEUSDT", "ENAUSDT",
    "LDOUSDT", "LTCUSDT", "AVAXUSDT", "DOGEUSDT"
)

DEPOSIT = 10000.0
RISK_PCT = 0.25                 # $25 риск на сделку (Hash Hedge)
MIN_IMPULSE_PCT = 2.0           # Минимальный движ от 2.0%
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
            time.sleep(0.05)
        except Exception as e:
            print(f"Ошибка {symbol}: {e}", flush=True)
            break

    if len(all_rows) < 2000:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["date"] = df["dt"].dt.date
    df["hour"] = df["dt"].dt.hour

    # Классический Ишимоку (9, 26, 52) со сдвигом облака на 26 свечей вперёд
    h, l = df["high"], df["low"]
    df["tenkan"] = (h.rolling(9).max() + l.rolling(9).min()) / 2.0
    df["kijun"] = (h.rolling(26).max() + l.rolling(26).min()) / 2.0
    span_a_raw = (df["tenkan"] + df["kijun"]) / 2.0
    span_b_raw = (h.rolling(52).max() + l.rolling(52).min()) / 2.0

    df["span_a"] = span_a_raw.shift(26)
    df["span_b"] = span_b_raw.shift(26)
    df["cloud_top"] = df[["span_a", "span_b"]].max(axis=1)
    df["cloud_bot"] = df[["span_a", "span_b"]].min(axis=1)

    return df.dropna().reset_index(drop=True)
def get_session_tag(hr_utc: int) -> str:
    # Алматы = UTC + 5:
    # 00..05 UTC = 05:00..10:59 Алматы (Азия)
    # 07..11 UTC = 12:00..16:59 Алматы (Европа)
    # 13..17 UTC = 18:00..22:59 Алматы (Америка)
    # 18..22 UTC = 23:00..03:59 Алматы (Поздняя Америка / Ночь)
    if 0 <= hr_utc < 6:
        return "ASIA"
    elif 7 <= hr_utc < 12:
        return "EU"
    elif 13 <= hr_utc < 18:
        return "US"
    elif 18 <= hr_utc < 23:
        return "NIGHT"
    return "NONE"

def backtest_ichimoku_all_sessions(df: pd.DataFrame, rr: float):
    closes = list(df["close"])
    highs = list(df["high"])
    lows = list(df["low"])
    tenkans = list(df["tenkan"])
    kijuns = list(df["kijun"])
    ctops = list(df["cloud_top"])
    cbots = list(df["cloud_bot"])
    hours = list(df["hour"])
    dates = list(df["date"])

    sess_results = {"ASIA": [], "EU": [], "US": [], "NIGHT": []}
    in_trade = False
    side, entry, sl, tp, cur_sess = None, 0.0, 0.0, 0.0, "NONE"
    traded_sessions = set()

    for i in range(5, len(df)):
        h, l, c = highs[i], lows[i], closes[i]

        if in_trade:
            if side == "LONG":
                if l <= sl:
                    sess_results[cur_sess].append(-1.05)
                    in_trade = False
                elif h >= tp:
                    sess_results[cur_sess].append(rr - 0.05)
                    in_trade = False
            else:
                if h >= sl:
                    sess_results[cur_sess].append(-1.05)
                    in_trade = False
                elif l <= tp:
                    sess_results[cur_sess].append(rr - 0.05)
                    in_trade = False
            continue

        d = dates[i]
        if d.weekday() >= 5 or (d.month, d.day) in HOLIDAYS:
            continue

        s_tag = get_session_tag(hours[i])
        if s_tag == "NONE":
            continue

        sess_key = (d, s_tag)
        if sess_key in traded_sessions:
            continue

        low_3 = min(lows[i-2], lows[i-1], lows[i])
        high_3 = max(highs[i-2], highs[i-1], highs[i])
        up_move = ((c - low_3) / low_3) * 100.0
        dn_move = ((high_3 - c) / high_3) * 100.0

        if up_move >= MIN_IMPULSE_PCT and c > ctops[i] and closes[i-3] <= ctops[i-3] and tenkans[i] > kijuns[i]:
            sl_cand = min(kijuns[i], ctops[i]) * 0.998
            risk = c - sl_cand
            sl_pct = (risk / c) * 100.0
            if 0.45 <= sl_pct <= 2.2:
                traded_sessions.add(sess_key)
                in_trade, side, entry, sl, cur_sess = True, "LONG", c, sl_cand, s_tag
                tp = entry + risk * rr

        elif dn_move >= MIN_IMPULSE_PCT and c < cbots[i] and closes[i-3] >= cbots[i-3] and tenkans[i] < kijuns[i]:
            sl_cand = max(kijuns[i], cbots[i]) * 1.002
            risk = sl_cand - c
            sl_pct = (risk / c) * 100.0
            if 0.45 <= sl_pct <= 2.2:
                traded_sessions.add(sess_key)
                in_trade, side, entry, sl, cur_sess = True, "SHORT", c, sl_cand, s_tag
                tp = entry - risk * rr

    return sess_results

def run_ichimoku_all():
    risk_usd = DEPOSIT * (RISK_PCT / 100.0)
    print(f"=== ИШИМОКУ (9,26,52) + ИМПУЛЬС >= {MIN_IMPULSE_PCT}% ПО ВСЕМ 4 СЕССИЯМ (365 ДНЕЙ | РИСК ${risk_usd}) ===", flush=True)

    data_map = {}
    for sym in SYMBOLS:
        df = download_year_15m(sym)
        if not df.empty:
            data_map[sym] = df

    sess_names = {
        "ASIA":  "1. АЗИЯ (05:00 - 11:00 Алматы)",
        "EU":    "2. ЕВРОПА (12:00 - 17:00 Алматы)",
        "US":    "3. АМЕРИКА (18:00 - 23:00 Алматы)",
        "NIGHT": "4. НОЧЬ / ПОЗДНЯЯ АМЕРИКА (23:00 - 04:00)"
    }

    for rr in (2.0, 3.0):
        print(f"\n==================== ТЕЙК-ПРОФИТ 1:{rr} ====================", flush=True)
        for s_tag, s_label in sess_names.items():
            all_r = []
            plus_coins = []
            for sym, df in data_map.items():
                res_dict = backtest_ichimoku_all_sessions(df, rr=rr)
                r_list = res_dict[s_tag]
                if r_list:
                    all_r.extend(r_list)
                    s_r = round(sum(r_list), 1)
                    if s_r > 0:
                        plus_coins.append((s_r, sym, len(r_list)))

            tot_cnt = len(all_r)
            wins = sum(1 for r in all_r if r > 0)
            wr = round((wins / tot_cnt) * 100.0, 1) if tot_cnt > 0 else 0.0
            tot_r = round(sum(all_r), 1)
            tot_usd = round(tot_r * risk_usd, 1)
            plus_coins.sort(reverse=True)
            top_str = ", ".join(f"{s} ({r:+}R, {c} сд.)" for r, s, c in plus_coins[:4])

            print(f"{s_label}", flush=True)
            print(f"   Сделок: {tot_cnt:3d} ({round(tot_cnt/12, 1)}/мес) | WR: {wr:4.1f}% | Итог: {tot_r:+6.1f}R ({tot_usd:+}$) | Лидеры: {top_str or 'нет'}", flush=True)

if __name__ == "__main__":
    run_ichimoku_all()
