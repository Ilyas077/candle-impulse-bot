import os
import json
import time
import base64
import requests
from datetime import datetime, timezone, timedelta

# ================= НАСТРОЙКИ 3-ГО БОТА «MACD ZERO-CROSS (ВСЕ 24 МОНЕТЫ | 1H | 1:3)» =================
TELEGRAM_TOKEN = "".join((os.environ.get("TG_TOKEN") or "").split())
CHAT_ID = "".join((os.environ.get("TG_CHAT_ID") or "").split())

DEPOSIT_USDT = 10000.0          # Размер счёта Hash Hedge ($10 000)
RISK_PCT = 0.25                 # Безопасный риск $25 на сделку
RR_RATIO = 3.0                  # Тейк-профит 1 к 3 (+$75 на сделку)
MAX_SIGNALS_PER_HOUR = 2        # Не больше 2 самых сильных сигналов за один час

# Все 24 ликвидные монеты — бот сканирует каждую из них каждый час 24/7:
SYMBOLS_24 = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "TRXUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT",
    "BCHUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT", "XLMUSDT", "HBARUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "NEARUSDT", "INJUSDT", "SUIUSDT"
)

STATE_FILE = "macd_state.json"
ALMATY_TZ = timezone(timedelta(hours=5))
# ===================================================================================================

TG_API = base64.b64decode("aHR0cHM6Ly9hcGkudGVsZWdyYW0ub3JnL2JvdA==").decode()
BINANCE_URL = base64.b64decode("aHR0cHM6Ly9kYXRhLWFwaS5iaW5hbmNlLnZpc2lvbi9hcGkvdjMva2xpbmVz").decode()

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
            timeout=10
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

def calc_atr_last(candles: list, period: int = 14) -> float:
    trs = []
    for i in range(1, len(candles)):
        h, l = candles[i].get("high"), candles[i].get("low")
        pc = candles[i - 1].get("close")
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr

def main():
    now_alm = datetime.now(ALMATY_TZ)
    time_str = now_alm.strftime("%d.%m %H:%M")
    now_ts = int(time.time())

    state = load_state()
    sent_map = {k: v for k, v in state.items() if isinstance(v, int) and now_ts - v < 86400}

    risk_usdt = DEPOSIT_USDT * (RISK_PCT / 100.0)
    candidates = []

    for sym in SYMBOLS_24:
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
        atr = calc_atr_last(candles, 14)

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
        strength = abs(h0) / atr

        if bull and now_ts - sent_map.get(f"{sym}_L", 0) >= 28800:
            sl = swing_low_12 - atr * 0.3
            risk_per_coin = c - sl
            sl_pct = round((risk_per_coin / c) * 100.0, 2)
            if risk_per_coin > 0 and sl_pct <= 8.0:
                tp = c + risk_per_coin * RR_RATIO
                pos_coins = round(risk_usdt / risk_per_coin, 3)
                pos_usdt = round(pos_coins * c, 1)
                profit_usdt = round(risk_usdt * RR_RATIO, 1)
                card = (
                    f"🟢📊 <b>MACD ZERO-CROSS LONG — {sym}.P (1H)</b>\n\n"
                    f"📈 Переход гистограммы выше 0 + наклон 2 баров (выше EMA 200)\n"
                    f"💰 Вход: <code>{fmt_price(c)}</code>\n"
                    f"🛑 Стоп за 12ч мин.: <code>{fmt_price(sl)}</code> (-{risk_usdt}$ | {sl_pct}%)\n"
                    f"🎯 Тейк-профит (1:{RR_RATIO}): <code>{fmt_price(tp)}</code> (+{profit_usdt}$)\n"
                    f"⚖️ Объём: <b>{pos_coins} {sym.replace('USDT', '')}</b> (~{pos_usdt}$)"
                )
                candidates.append((strength, f"{sym}_L", card))

        elif bear and now_ts - sent_map.get(f"{sym}_S", 0) >= 28800:
            sl = swing_high_12 + atr * 0.3
            risk_per_coin = sl - c
            sl_pct = round((risk_per_coin / c) * 100.0, 2)
            if risk_per_coin > 0 and sl_pct <= 8.0:
                tp = c - risk_per_coin * RR_RATIO
                pos_coins = round(risk_usdt / risk_per_coin, 3)
                pos_usdt = round(pos_coins * c, 1)
                profit_usdt = round(risk_usdt * RR_RATIO, 1)
                card = (
                    f"🔴📊 <b>MACD ZERO-CROSS SHORT — {sym}.P (1H)</b>\n\n"
                    f"📉 Переход гистограммы ниже 0 + наклон 2 баров (ниже EMA 200)\n"
                    f"💰 Вход: <code>{fmt_price(c)}</code>\n"
                    f"🛑 Стоп за 12ч макс.: <code>{fmt_price(sl)}</code> (-{risk_usdt}$ | {sl_pct}%)\n"
                    f"🎯 Тейк-профит (1:{RR_RATIO}): <code>{fmt_price(tp)}</code> (+{profit_usdt}$)\n"
                    f"⚖️ Объём: <b>{pos_coins} {sym.replace('USDT', '')}</b> (~{pos_usdt}$)"
                )
                candidates.append((strength, f"{sym}_S", card))

        time.sleep(0.08)

    candidates.sort(key=lambda x: x[0], reverse=True)
    selected = candidates[:MAX_SIGNALS_PER_HOUR]

    for _, state_key, _ in selected:
        sent_map.update({state_key: now_ts})

    save_state(sent_map)

    if selected:
        header = (
            f"📊 <b>БОТ №3: СТАРТ ВОЛНЫ MACD (24 МОНЕТЫ | 1:3) | {time_str}</b>\n"
            f"👉 <i>Действие: вход по рынку, стоп за 12ч экстремум</i>\n\n"
        )
        send_telegram(header + "\n\n".join(x[2] for x in selected))
    else:
        print(f"[{time_str}] Проверены все 24 монеты. Новых переходов MACD через 0 нет.", flush=True)

if __name__ == "__main__":
    main()
