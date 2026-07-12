# -*- coding: utf-8 -*-
"""국내 종목 스크리닝 + 매매신호 계산 (finance_jobs/scrapers 에서 공개 배포용으로 포팅,
비공개 설정/워치리스트에 대한 의존성 없음)."""

import re
import math
import requests
import yfinance as yf
from yfinance import EquityQuery, ETFQuery

KR_CAP_TIERS = [
    (1e12, None, 100),
    (1e11, 1e12, 100),
    (1e10, 1e11, 100),
]

FIXED_MAJOR_ETFS = {
    "069500.KS": "KODEX 200", "102110.KS": "TIGER 200", "278530.KS": "KODEX 200TR",
    "294400.KS": "KIWOOM 200 Total Return ETF", "148020.KS": "KBSTAR 200", "226490.KS": "KODEX 코스피",
    "229200.KS": "KODEX 코스닥150", "091160.KS": "KODEX 반도체", "091180.KS": "KODEX 자동차",
    "139660.KS": "KODEX 200 선물인버스2X", "114800.KS": "KODEX 인버스", "133690.KS": "TIGER 미국나스닥100",
    "360750.KS": "TIGER 미국S&P500", "381170.KS": "TIGER 미국테크TOP10",
}


def _extract_quotes(res: dict) -> list[dict]:
    quotes = (res or {}).get("quotes", [])
    out = []
    for q in quotes:
        out.append({
            "ticker": q.get("symbol"),
            "name": q.get("shortName") or q.get("longName") or q.get("symbol"),
        })
    return out


def _screen_cap_tier(min_cap, max_cap, min_volume, size):
    criteria = [
        EquityQuery("gte", ["intradaymarketcap", min_cap]),
        EquityQuery("eq", ["region", "kr"]),
        EquityQuery("gt", ["dayvolume", min_volume]),
    ]
    if max_cap is not None:
        criteria.append(EquityQuery("lte", ["intradaymarketcap", max_cap]))
    try:
        res = yf.screen(EquityQuery("and", criteria), sortField="dayvolume", sortAsc=False, size=size)
    except Exception:
        return []
    return _extract_quotes(res)


def screen_kr_all_caps(min_volume: int = 30_000) -> list[dict]:
    results, seen = [], set()
    for min_cap, max_cap, size in KR_CAP_TIERS:
        for r in _screen_cap_tier(min_cap, max_cap, min_volume, size):
            if r["ticker"] and r["ticker"] not in seen:
                seen.add(r["ticker"])
                results.append(r)
    return results


def screen_kr_etfs(min_volume: int = 10_000, size: int = 250) -> list[dict]:
    try:
        q = ETFQuery("and", [
            ETFQuery("eq", ["region", "kr"]),
            ETFQuery("gt", ["dayvolume", min_volume]),
        ])
        res = yf.screen(q, sortField="dayvolume", sortAsc=False, size=size)
    except Exception:
        return []
    return _extract_quotes(res)


def has_hangul(s: str) -> bool:
    return any("가" <= ch <= "힣" for ch in s or "")


def resolve_kr_name(ticker: str) -> str | None:
    code = ticker.split(".")[0]
    try:
        resp = requests.get(f"https://finance.naver.com/item/main.naver?code={code}",
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        text = resp.content.decode("utf-8", errors="replace")
        m = re.search(r"<title>(.*?)\s*:\s*", text)
        name = m.group(1).strip() if m else None
        return name if name and has_hangul(name) else None
    except Exception:
        return None


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    ups, downs = [], []
    for i in range(-period, 0):
        diff = closes[i] - closes[i - 1]
        (ups if diff > 0 else downs).append(abs(diff))
    avg_up = sum(ups) / period
    avg_down = sum(downs) / period
    if avg_down == 0:
        return 100.0
    return 100 - (100 / (1 + avg_up / avg_down))


def _wilder_ewm(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 1 / period
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1 - alpha) * out[-1])
    return out


def _adx(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    n = len(closes)
    if n < period * 2:
        return None
    plus_dm, minus_dm, tr = [0.0], [0.0], [0.0]
    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        plus_dm.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0) else 0.0)
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

    atr = _wilder_ewm(tr, period)
    plus_dm_s = _wilder_ewm(plus_dm, period)
    minus_dm_s = _wilder_ewm(minus_dm, period)

    dx = []
    for a, p, m in zip(atr, plus_dm_s, minus_dm_s):
        if a == 0:
            dx.append(0.0)
            continue
        plus_di = 100 * p / a
        minus_di = 100 * m / a
        di_sum = plus_di + minus_di
        dx.append(100 * abs(plus_di - minus_di) / di_sum if di_sum else 0.0)

    adx_series = _wilder_ewm(dx, period)
    return round(adx_series[-1], 1) if adx_series else None


def _signal_from_ohlcv(ticker, closes, volumes=None, highs=None, lows=None, trend_stop_loss_pct=15.0):
    if len(closes) < 21:
        return None
    ma5 = sum(closes[-5:]) / 5
    ma20 = sum(closes[-20:]) / 20
    rsi = _rsi(closes, 14)
    if rsi is None:
        return None
    current = closes[-1]

    adx = None
    if highs and lows and len(highs) == len(closes) and len(lows) == len(closes):
        adx = _adx(highs, lows, closes)
    regime = ("추세형" if adx >= 25 else "변동성형") if adx is not None else None

    rolling_peak = max(closes[-60:]) if len(closes) >= 60 else max(closes)
    drop_from_peak_pct = (1 - current / rolling_peak) * 100 if rolling_peak else 0

    if ma5 > ma20 and rsi <= 50:
        signal = "매수"
    elif regime == "추세형":
        signal = "매도" if drop_from_peak_pct >= trend_stop_loss_pct else "유예"
    elif ma5 < ma20 and rsi >= 50:
        signal = "매도"
    else:
        signal = "유예"

    return {
        "ticker": ticker,
        "current": round(current, 2),
        "rsi": round(rsi, 1),
        "signal": signal,
        "regime": regime,
    }


def scan_tickers(tickers: list[str]) -> list[dict]:
    if not tickers:
        return []
    try:
        data = yf.download(tickers, period="6mo", interval="1d", group_by="ticker",
                            threads=True, progress=False, auto_adjust=True)
    except Exception:
        return []

    results = []
    for ticker in tickers:
        try:
            sub = data[ticker].dropna(subset=["Close", "High", "Low"]) if len(tickers) > 1 \
                else data.dropna(subset=["Close", "High", "Low"])
            closes = sub["Close"].tolist()
            volumes = sub["Volume"].tolist() if "Volume" in sub.columns else None
            highs = sub["High"].tolist() if "High" in sub.columns else None
            lows = sub["Low"].tolist() if "Low" in sub.columns else None
        except Exception:
            continue
        sig = _signal_from_ohlcv(ticker, closes, volumes, highs, lows)
        if sig:
            results.append(sig)
    return results
