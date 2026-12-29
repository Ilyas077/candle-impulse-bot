import os
import json
import time
import base64
import requests
from datetime import datetime, timezone, timedelta

# ================= НАСТРОЙКИ 3-ГО БОТА «MACD ZERO-CROSS (24 МОНЕТЫ -> ТОП-6 | 1:3)» =================
TELEGRAM_TOKEN = "".join((os.environ.get("TG_TOKEN") or "").split())
CHAT_ID = "".join((os.environ.get("TG_CHAT_ID") or "").split())

DEPOSIT_USDT = 10000.0          # Размер счёта Hash Hedge ($10 000)
RISK_PCT = 0.25                 # Безопасный риск $25 на сделку
RR_RATIO = 3.0                  # Абсолютный победитель теста: тейк 1 к 3 (+$75 на сделку)
MAX_SIGNALS_PER_HOUR = 2        # Не больше 2 сигналов за один час

# Все 24 ликвидные монеты проп-фирм, из которых бот каждые 14 дней сам отбирает ТОП-6
CANDIDATE_SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "TRXUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT",
    "BCHUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT", "XLMUSDT", "HBARUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "NEARUSDT", "INJUSDT", "SUIUSDT"
)

# Актуальная ТОП-6 победителей по свежему тесту с RR 1:3 (+113.0R / +$2 825.0):
DEFAULT_ACTIVE = ["ATOMUSDT", "BNBUSDT", "UNIUSDT", "ETCUSDT", "APTUSDT", "SOLUSDT"]

HOLIDAYS = ((12, 25), (1, 1))
STATE_FILE = "macd_state.json"
ALMATY_TZ = timezone(timedelta(hours=5))
# ===================================================================================================

TG_API = base64.b64decode("aHR0cHM6Ly9hcGkudGVsZWdyYW0ub3JnL2JvdA==").decode()
BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

def wait_for_1h_close():
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return
    now = time.time()
    rem = 3600 - (now % 3600)
    if 0 < rem <= 240:
        print(f"Ждём закрытия 1H свечи: {round(rem + 3.0, 1)} сек...", flush=True)
        time.sleep(rem + 3.0)

def fmt_price(val: float) -> str:
    if val >= 100:
        return f"{val:.2f}"
    elif val >= 1:
        return f"{val:.4f}"
    return f"{val:.5f}"

def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}

def save_state(state: dict):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Ошибка сохранения state: {e}", flush=True)

def send_telegram(text: str):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Ошибка: не заданы TG_TOKEN или TG_CHAT_ID", flush=True)
        return
    url = f"{TG_API}{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        print(f"TG {r.status_code}: {r.text[:80]}", flush=True)
    except Exception as e:
        print(f"Ошибка Telegram: {e}", flush=True)

def get_1h_candles(symbol: str, limit: int = 250) -> list:
    now_ms = int(time.time() * 1000)
    try:
        resp = requests.get(
            BINANCE_URL,
            params={"symbol": symbol, "interval": "1h", "limit": limit},
            timeout=12
        ).json()
        if isinstance(resp, list) and len(resp) > 205:
            candles = []
            for item in resp:
                it = iter(item)
                open_ms = int(next(it))
                if open_ms + 3600_000 <= now_ms:
                    candles.append({
                        "time": open_ms,
                        "open": float(next(it)),
                        "high": float(next(it)),
                        "low": float(next(it)),
                        "close": float(next(it)),
                        "vol": float(next(it))
                    })
            return candles
    except Exception as e:
        print(f"Ошибка загрузки {symbol}: {e}", flush=True)
    return []
def calc_ema_series(closes: list, period: int) -> list:
    n = len(closes)
    res = list(0.0 for _ in range(n))
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    res[period - 1] = ema
    for i in range(period, n):
        ema = closes[i] * k + ema * (1.0 - k)
        res[i] = ema
    return res

def calc_atr_series(candles: list, period: int = 14) -> list:
    n = len(candles)
    atrs = list(0.0 for _ in range(n))
    trs = [0.0]
    for i in range(1, n):
        h, l = candles[i].get("high"), candles[i].get("low")
        pc = candles[i - 1].get("close")
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if n <= period:
        return atrs
    atr = sum(trs[1:period + 1]) / period
    atrs[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + trs[i]) / period
        atrs[i] = atr
    return atrs

def run_reoptimize_macd_85d() -> list:
    """Раз в 14 дней проверяет все 24 монеты за свежие 85 дней с RR 1:3 и отбирает ТОП-6."""
    scored = []
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 85 * 24 * 3600 * 1000

    for sym in CANDIDATE_SYMBOLS:
        all_c = []
        cur = start_ms
        while cur < now_ms:
            try:
                r = requests.get(BINANCE_URL, params={"symbol": sym, "interval": "1h", "startTime": cur, "limit": 1000}, timeout=12).json()
                if not isinstance(r, list) or not r:
                    break
                for item in r:
                    it = iter(item)
                    ts_v = int(next(it))
                    if ts_v + 3600_000 <= now_ms:
                        all_c.append({"time": ts_v, "open": float(next(it)), "high": float(next(it)), "low": float(next(it)), "close": float(next(it))})
                cur = all_c[-1]["time"] + 3600_000
                time.sleep(0.04)
            except Exception:
                break

        if len(all_c) < 250:
            continue

        closes = [c["close"] for c in all_c]
        highs = [c["high"] for c in all_c]
        lows = [c["low"] for c in all_c]
        e12 = calc_ema_series(closes, 12)
        e26 = calc_ema_series(closes, 26)
        macd_l = [e12[i] - e26[i] for i in range(len(closes))]
        sig_l = calc_ema_series(macd_l, 9)
        hist = [macd_l[i] - sig_l[i] for i in range(len(closes))]
        e200 = calc_ema_series(closes, 200)
        atrs = calc_atr_series(all_c, 14)

        net_r, tr_cnt = 0.0, 0
        in_tr, side, sl, tp = False, None, 0.0, 0.0

        for i in range(205, len(all_c)):
            h, l, c = highs[i], lows[i], closes[i]
            if in_tr:
                if side == "LONG":
                    if l <= sl: net_r -= 1.05; in_tr = False
                    elif h >= tp: net_r += (RR_RATIO - 0.05); in_tr = False
                else:
                    if h >= sl: net_r -= 1.05; in_tr = False
                    elif l <= tp: net_r += (RR_RATIO - 0.05); in_tr = False
                continue

            atr = atrs[i]
            if atr <= 0 or abs(hist[i]) < atr * 0.05:
                continue

            if (hist[i] > hist[i-1] > 0) and (hist[i-2] <= 0) and (c > e200[i]):
                sl_c = min(lows[i-11:i+1]) - atr * 0.3
                risk = c - sl_c
                if risk > 0 and (risk / c) <= 0.08:
                    in_tr, side, sl, tp = True, "LONG", sl_c, c + risk * RR_RATIO
                    tr_cnt += 1
            elif (hist[i] < hist[i-1] < 0) and (hist[i-2] >= 0) and (c < e200[i]):
                sl_c = max(highs[i-11:i+1]) + atr * 0.3
                risk = sl_c - c
                if risk > 0 and (risk / c) <= 0.08:
                    in_tr, side, sl, tp = True, "SHORT", sl_c, c - risk * RR_RATIO
                    tr_cnt += 1

        if tr_cnt >= 4 and net_r > 0:
            scored.append((round(net_r, 1), sym))

    scored.sort(reverse=True)
    top_s = [s for _, s in scored[:6]]
    return top_s if len(top_s) >= 3 else list(DEFAULT_ACTIVE)

def main():
    # wait_for_1h_close()

    now_alm = datetime.now(ALMATY_TZ)
    time_str = now_alm.strftime("%d.%m %H:%M")
    now_ts = int(time.time())

    state = load_state()
    last_opt_ts = state.get("last_opt_ts", 0)
    active_symbols = state.get("active_symbols", list(DEFAULT_ACTIVE))

    if (now_alm.weekday() == 6 and now_ts - last_opt_ts >= 10 * 86400) or last_opt_ts == 0:
        print(f"[{time_str}] Запуск плановой авто-адаптации MACD-бота по 24 монетам за 85 дней...", flush=True)
        active_symbols = run_reoptimize_macd_85d()
        last_opt_ts = now_ts
        state.update({"active_symbols": active_symbols, "last_opt_ts": last_opt_ts})
        save_state(state)
        send_telegram(f"🔄 <b>АВТО-АДАПТАЦИЯ MACD-БОТА (24 -> ТОП-6 | RR 1:3)</b>\nАктуальные лидеры на следующие 14 дней:\n<b>{', '.join(active_symbols)}</b>")

   # if now_alm.weekday() >= 5 or (now_alm.month, now_alm.day) in HOLIDAYS:
       # print(f"[{time_str}] Выходной или праздник. Бот спит.", flush=True)
       # return

    sent_map = state.get("sent", {})
    sent_map = {k: v for k, v in sent_map.items() if isinstance(v, int) and now_ts - v < 86400}

    risk_usdt = DEPOSIT_USDT * (RISK_PCT / 100.0)
    signals = []

    for sym in active_symbols:
        if len(signals) >= MAX_SIGNALS_PER_HOUR:
            break

        candles = get_1h_candles(sym, limit=250)
        if len(candles) < 210:
            continue

        closes = [c["close"] for c in candles]
        highs = [c["high"] for c in candles]
        lows = [c["low"] for c in candles]

        ema12 = calc_ema_series(closes, 12)
        ema26 = calc_ema_series(closes, 26)
        macd_line = [ema12[i] - ema26[i] for i in range(len(closes))]
        sig_line = calc_ema_series(macd_line, 9)
        hist = [macd_line[i] - sig_line[i] for i in range(len(closes))]

        ema200 = calc_ema_series(closes, 200)[-1]
        atr = calc_atr_series(candles, 14)[-1]

        if atr <= 0:
            continue

        c = closes[-1]
        h0, h1, h2 = hist[-1], hist[-2], hist[-3]

        if abs(h0) < atr * 0.05:
            continue

        bull = (h0 > h1 > 0) and (h2 <= 0) and (c > ema200)
        bear = (h0 < h1 < 0) and (h2 >= 0) and (c < ema200)

        swing_low_12 = min(lows[-12:])
        swing_high_12 = max(highs[-12:])

        if bull and now_ts - sent_map.get(f"{sym}_L", 0) >= 28800:
            sl = swing_low_12 - atr * 0.3
            risk_per_coin = c - sl
            sl_pct = round((risk_per_coin / c) * 100.0, 2)
            if risk_per_coin > 0 and sl_pct <= 8.0:
                sent_map.update({f"{sym}_L": now_ts})
                tp = c + risk_per_coin * RR_RATIO
                pos_coins = round(risk_usdt / risk_per_coin, 3)
                pos_usdt = round(pos_coins * c, 1)
                profit_usdt = round(risk_usdt * RR_RATIO, 1)
                signals.append(
                    f"🟢📊 <b>MACD ZERO-CROSS LONG — {sym}.P (1H)</b>\n\n"
                    f"📈 Переход гистограммы выше 0 + наклон 2 баров (выше EMA 200)\n"
                    f"💰 Вход: <code>{fmt_price(c)}</code>\n"
                    f"🛑 Стоп за 12ч мин.: <code>{fmt_price(sl)}</code> (-{risk_usdt}$ | {sl_pct}%)\n"
                    f"🎯 Тейк-профит (1:{RR_RATIO}): <code>{fmt_price(tp)}</code> (+{profit_usdt}$)\n"
                    f"⚖️ Объём: <b>{pos_coins} {sym.replace('USDT', '')}</b> (~{pos_usdt}$)"
                )

        elif bear and now_ts - sent_map.get(f"{sym}_S", 0) >= 28800:
            sl = swing_high_12 + atr * 0.3
            risk_per_coin = sl - c
            sl_pct = round((risk_per_coin / c) * 100.0, 2)
            if risk_per_coin > 0 and sl_pct <= 8.0:
                sent_map.update({f"{sym}_S": now_ts})
                tp = c - risk_per_coin * RR_RATIO
                pos_coins = round(risk_usdt / risk_per_coin, 3)
                pos_usdt = round(pos_coins * c, 1)
                profit_usdt = round(risk_usdt * RR_RATIO, 1)
                signals.append(
                    f"🔴📊 <b>MACD ZERO-CROSS SHORT — {sym}.P (1H)</b>\n\n"
                    f"📉 Переход гистограммы ниже 0 + наклон 2 баров (ниже EMA 200)\n"
                    f"💰 Вход: <code>{fmt_price(c)}</code>\n"
                    f"🛑 Стоп за 12ч макс.: <code>{fmt_price(sl)}</code> (-{risk_usdt}$ | {sl_pct}%)\n"
                    f"🎯 Тейк-профит (1:{RR_RATIO}): <code>{fmt_price(tp)}</code> (+{profit_usdt}$)\n"
                    f"⚖️ Объём: <b>{pos_coins} {sym.replace('USDT', '')}</b> (~{pos_usdt}$)"
                )

        time.sleep(0.12)

    save_state({"sent": sent_map, "active_symbols": active_symbols, "last_opt_ts": last_opt_ts})

    if signals:
        header = f"📊 <b>БОТ №3: СТАРТ ВОЛНЫ MACD (1:3) | {time_str}</b>\n👉 <i>Действие: вход по рынку, стоп за 12ч экстремум</i>\n\n"

        send_telegram(header + "\n\n".join(signals))
    else:
        print(f"[{time_str}] Новых переходов MACD через 0 по {active_symbols} нет.", flush=True)

if __name__ == "__main__":
    main()
