import os
import time
import base64
import requests
import pandas as pd
import numpy as np

TG_TOKEN = "".join((os.environ.get("TG_TOKEN") or "").split())
CHAT_ID = "".join((os.environ.get("TG_CHAT_ID") or "").split())

TG_API = base64.b64decode("aHR0cHM6Ly9hcGkudGVsZWdyYW0ub3JnL2JvdA==").decode()
BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def send_tg(text: str):
    if not TG_TOKEN or not CHAT_ID:
        print(text, flush=True)
        return
    try:
        requests.post(
            f"{TG_API}{TG_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=15
        )
    except Exception as e:
        print(f"TG err: {e}", flush=True)

def download_year_15m(symbol: str) -> pd.DataFrame:
    """Скачивает ~35 000 свечей (15m) за последние 365 дней с Binance Vision."""
    print(f"Загрузка 15m истории за 365 дней для {symbol}...", flush=True)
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
            time.sleep(0.08)
        except Exception as e:
            print(f"Ошибка загрузки: {e}", flush=True)
            break

    df = pd.DataFrame(all_rows, columns=("ts", "open", "high", "low", "close", "vol"))
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["date"] = df["dt"].dt.date
    df["hour"] = df["dt"].dt.hour
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
    df["vol_sma"] = df["vol"].rolling(20).mean()
    print(f"{symbol}: загружено {len(df)} свечей.", flush=True)
    return df
def test_asia_strategy(df: pd.DataFrame, mode: str, min_rng_pct: float, max_rng_pct: float, rr: float, use_trend: bool, use_vol: bool):
    """
    Азия: 00:00 - 06:59 UTC (05:00 - 11:59 Алматы).
    Торговое окно (Лондон/Европа): 07:00 - 11:59 UTC (12:00 - 16:59 Алматы).
    mode='BREAKOUT' -> вход на пробой границы Азии.
    mode='SWEEP' -> вход на ложный вынос (возврат внутрь Азии после снятия ликвидности).
    """
    results = []
    grouped = df.groupby("date")

    for _, day_df in grouped:
        asia = day_df[(day_df["hour"] >= 0) & (day_df["hour"] < 7)]
        session = day_df[(day_df["hour"] >= 7) & (day_df["hour"] < 15)]
        if len(asia) < 20 or len(session) < 12:
            continue

        a_high = float(asia["high"].max())
        a_low = float(asia["low"].min())
        rng_pct = ((a_high - a_low) / a_low) * 100.0
        if rng_pct < min_rng_pct or rng_pct > max_rng_pct:
            continue

        trade = None  # (side, entry, sl, tp)
        swept_high = False
        swept_low = False

        for _, row in session.iterrows():
            h, l, c, o = float(row["high"]), float(row["low"]), float(row["close"]), float(row["open"])
            hr = int(row["hour"])

            if trade is not None:
                side, entry, sl, tp = trade
                if side == "LONG":
                    if l <= sl:
                        results.append(-1.0)
                        break
                    elif h >= tp:
                        results.append(rr)
                        break
                else:
                    if h >= sl:
                        results.append(-1.0)
                        break
                    elif l <= tp:
                        results.append(rr)
                        break
                continue

            # Ищем вход только в первые 4 часа после Азии (07:00 - 10:59 UTC)
            if hr >= 11:
                break

            vol_ok = (float(row["vol"]) >= float(row["vol_sma"]) * 1.1) if use_vol else True
            up_trend = (c > float(row["ema200"])) if use_trend else True
            dn_trend = (c < float(row["ema200"])) if use_trend else True

            if mode == "BREAKOUT":
                if c > a_high and up_trend and vol_ok:
                    entry = c
                    sl = max(a_low, entry - (a_high - a_low) * 0.75)
                    risk = entry - sl
                    if risk > 0:
                        trade = ("LONG", entry, sl, entry + risk * rr)
                elif c < a_low and dn_trend and vol_ok:
                    entry = c
                    sl = min(a_high, entry + (a_high - a_low) * 0.75)
                    risk = sl - entry
                    if risk > 0:
                        trade = ("SHORT", entry, sl, entry - risk * rr)

            elif mode == "SWEEP":
                if h > a_high:
                    swept_high = True
                if l < a_low:
                    swept_low = True

                # Ложный вынос верха и возврат под границу Азии -> SHORT
                if swept_high and c < a_high and c < o and dn_trend and vol_ok:
                    entry = c
                    sl = a_high * 1.002
                    risk = sl - entry
                    if risk > 0:
                        trade = ("SHORT", entry, sl, entry - risk * rr)
                # Ложный вынос низа и возврат над границей Азии -> LONG
                elif swept_low and c > a_low and c > o and up_trend and vol_ok:
                    entry = c
                    sl = a_low * 0.998
                    risk = entry - sl
                    if risk > 0:
                        trade = ("LONG", entry, sl, entry + risk * rr)

    total = len(results)
    if total < 25:
        return 0, 0.0, -999.0
    wins = sum(1 for r in results if r > 0)
    wr = round((wins / total) * 100.0, 1)
    net_r = round(sum(results) - total * 0.05, 1)  # Вычитаем 0.05R на комиссию биржи
    return total, wr, net_r

def run_optimizer():
    report_lines = ["🔬 <b>ОПТИМИЗАЦИЯ СЕССИОННОЙ СТРАТЕГИИ ЗА 1 ГОД (15M)</b>\n"]

    for sym in ("ETHUSDT", "SOLUSDT"):
        df = download_year_15m(sym)
        if df.empty:
            continue

        combos = []
        for mode in ("BREAKOUT", "SWEEP"):
            for min_r, max_r in ((0.4, 2.5), (0.6, 3.5), (0.8, 4.5)):
                for rr in (1.5, 2.0, 2.5, 3.0):
                    for use_trend in (True, False):
                        for use_vol in (True, False):
                            cnt, wr, net_r = test_asia_strategy(df, mode, min_r, max_r, rr, use_trend, use_vol)
                            if cnt >= 25:
                                combos.append((net_r, wr, cnt, mode, f"{min_r}-{max_r}%", rr, use_trend, use_vol))

        combos.sort(key=lambda x: x[0], reverse=True)
        report_lines.append(f"🪙 <b>{sym} — ТОП-3 за 365 дней:</b>")
        for idx, c in enumerate(combos[:3], 1):
            net_r, wr, cnt, mode, rng, rr, tr, vl = c
            m_name = "Пробой Азии" if mode == "BREAKOUT" else "Ложный вынос (Sweep)"
            tr_txt = "+EMA200" if tr else "без EMA"
            vl_txt = "+Объём" if vl else ""
            report_lines.append(
                f"{idx}. <b>{net_r:+}R</b> | WR: <b>{wr}%</b> ({cnt} сд.)\n"
                f"   └ {m_name} | Азия: {rng} | RR 1:{rr} ({tr_txt} {vl_txt})"
            )
        report_lines.append("")

    full_msg = "\n".join(report_lines)
    print(full_msg.replace("<b>", "").replace("</b>", ""), flush=True)
    send_tg(full_msg)

if __name__ == "__main__":
    run_optimizer()
