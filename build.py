# -*- coding: utf-8 -*-
"""낙폭계 페이지 전체 빌드 스크립트 — 데이터 수집부터 docs/index.html 생성까지 한 번에 실행.
GitHub Actions에서 장중 15분마다 이 스크립트를 돌려 GitHub Pages에 배포함."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yfinance as yf

from scrapers import (
    screen_kr_all_caps, screen_kr_etfs, scan_tickers, resolve_kr_name, FIXED_MAJOR_ETFS,
)

ROOT = Path(__file__).parent
DOCS = ROOT / "docs"
NAME_CACHE_PATH = ROOT / "data" / "name_kr_cache.json"

TIERS = {
    "KOSPI": [(-5, "정상"), (-10, "관심"), (-15, "조정"), (-999, "경계")],
    "KOSDAQ": [(-9, "정상"), (-14, "관심"), (-20, "조정"), (-999, "경계")],
}

TIER_META = {
    "정상": {"class": "calm", "label": "정상"},
    "관심": {"class": "watch", "label": "관심"},
    "조정": {"class": "correction", "label": "조정"},
    "경계": {"class": "alert", "label": "경계"},
}

ZONE_TEXT = {
    "KOSPI": [("calm", "0 ~ -5%"), ("watch", "-5 ~ -10%"), ("correction", "-10 ~ -15%"), ("alert", "-15% 이하")],
    "KOSDAQ": [("calm", "0 ~ -9%"), ("watch", "-9 ~ -14%"), ("correction", "-14 ~ -20%"), ("alert", "-20% 이하")],
}

INDEX_TICKERS = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11"}


def tier_of(index, mdd):
    for threshold, name in TIERS[index]:
        if mdd >= threshold:
            return name
    return "경계"


def build_index_data():
    """코스피/코스닥 2년치 일봉 -> 52주 롤링 고점 대비 MDD 계산"""
    out = {}
    for key, ticker in INDEX_TICKERS.items():
        hist = yf.Ticker(ticker).history(period="2y", interval="1d")
        closes = hist["Close"].dropna()
        rolling_high = closes.rolling(252, min_periods=60).max()
        mdd = (closes / rolling_high - 1) * 100
        series = [
            {"date": d.strftime("%Y-%m-%d"), "mdd": round(float(m), 2)}
            for d, m in zip(closes.index, mdd)
            if m == m  # NaN 제외
        ]
        current = float(closes.iloc[-1])
        fifty_two_wk_high = float(rolling_high.iloc[-1])
        current_mdd = round((current / fifty_two_wk_high - 1) * 100, 2)
        out[key] = {
            "series": series,
            "current": round(current, 2),
            "fifty_two_wk_high": round(fifty_two_wk_high, 2),
            "current_mdd": current_mdd,
            "tier": tier_of(key, current_mdd),
        }
    return out


def build_stock_data():
    """코스피·코스닥 전종목/ETF 유니버스 + 매매신호 + MDD + 한글명"""
    universe = {}
    for r in screen_kr_all_caps() + screen_kr_etfs(size=250):
        t = r.get("ticker")
        if t and t not in universe:
            universe[t] = r.get("name") or t
    for t, n in FIXED_MAJOR_ETFS.items():
        universe.setdefault(t, n)

    tickers = list(universe.keys())
    sig_map = {s["ticker"]: s for s in scan_tickers(tickers)}

    data = yf.download(tickers, period="1y", interval="1d", group_by="ticker",
                        threads=True, progress=False, auto_adjust=True)

    name_cache = {}
    if NAME_CACHE_PATH.exists():
        name_cache = json.loads(NAME_CACHE_PATH.read_text(encoding="utf-8"))

    out = []
    for t in tickers:
        try:
            sub = data[t].dropna(subset=["Close"]) if len(tickers) > 1 else data.dropna(subset=["Close"])
            closes = sub["Close"]
        except Exception:
            continue
        if len(closes) < 30:
            continue
        current = float(closes.iloc[-1])
        high52 = float(closes.max())
        mdd = round((current / high52 - 1) * 100, 2)
        sig = sig_map.get(t)

        if t not in name_cache:
            resolved = resolve_kr_name(t)
            if resolved:
                name_cache[t] = resolved

        out.append({
            "ticker": t,
            "name": universe.get(t, t),
            "price": round(current, 2),
            "high52": round(high52, 2),
            "mdd": mdd,
            "signal": sig["signal"] if sig else None,
            "rsi": sig["rsi"] if sig else None,
            "regime": sig.get("regime") if sig else None,
            "name_kr": name_cache.get(t, ""),
        })

    NAME_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    NAME_CACHE_PATH.write_text(json.dumps(name_cache, ensure_ascii=False), encoding="utf-8")
    return out


def gauge_card(index_key, label, d):
    tier = TIER_META[d["tier"]]
    zones_html = "".join(
        f'<span class="zone-key__item"><i class="zone-key__dot zone-key__dot--{cls}"></i>{rng}</span>'
        for cls, rng in ZONE_TEXT[index_key]
    )
    return f"""
    <article class="gauge-card">
      <div class="gauge-card__top">
        <span class="gauge-card__label">{label}</span>
        <span class="tier-chip tier-chip--{tier['class']}">{tier['label']}</span>
      </div>
      <div class="gauge-visual">
        <canvas id="gauge-{index_key}" width="640" height="420" role="img" aria-label="{label} 낙폭 계기판, 현재 {d['current_mdd']:+.1f}퍼센트"></canvas>
        <div class="gauge-visual__readout">
          <span class="gauge-visual__value">{d['current_mdd']:+.1f}<small>%</small></span>
          <span class="gauge-visual__caption">52주 고점 대비</span>
        </div>
      </div>
      <dl class="gauge-card__facts">
        <div><dt>현재가</dt><dd>{d['current']:,.2f}</dd></div>
        <div><dt>52주 고점</dt><dd>{d['fifty_two_wk_high']:,.2f}</dd></div>
      </dl>
      <div class="zone-key">{zones_html}</div>
    </article>"""


def render_html(summary, stock_data):
    chart_json = json.dumps({"KOSPI": summary["KOSPI"]["series"], "KOSDAQ": summary["KOSDAQ"]["series"]}, ensure_ascii=False)
    stock_json = json.dumps(stock_data, ensure_ascii=False)

    kospi_series_desc = summary["KOSPI"]["series"][::-1][:20]
    kosdaq_map = {d["date"]: d["mdd"] for d in summary["KOSDAQ"]["series"]}
    rows_html = []
    for row in kospi_series_desc:
        date_s, k_mdd = row["date"], row["mdd"]
        q_mdd = kosdaq_map.get(date_s)
        if q_mdd is None:
            continue
        k_meta = TIER_META[tier_of("KOSPI", k_mdd)]
        q_meta = TIER_META[tier_of("KOSDAQ", q_mdd)]
        rows_html.append(f"""
      <tr>
        <td class="mono">{date_s}</td>
        <td class="mono num">{k_mdd:+.1f}%</td>
        <td><span class="tier-chip tier-chip--{k_meta['class']} tier-chip--sm">{k_meta['label']}</span></td>
        <td class="mono num">{q_mdd:+.1f}%</td>
        <td><span class="tier-chip tier-chip--{q_meta['class']} tier-chip--sm">{q_meta['label']}</span></td>
      </tr>""")

    updated_str = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
    data_date = summary["KOSPI"]["series"][-1]["date"]
    n_named = sum(1 for s in stock_data if s.get("name_kr"))

    font_faces = "\n".join(
        f"@font-face{{font-family:'{fam}';font-style:normal;font-weight:{w};font-display:swap;src:url('fonts/{fname}') format('truetype');}}"
        for fam, w, fname in [
            ("Zilla Slab", 400, "zilla-400.ttf"), ("Zilla Slab", 500, "zilla-500.ttf"),
            ("Zilla Slab", 600, "zilla-600.ttf"), ("Zilla Slab", 700, "zilla-700.ttf"),
            ("Work Sans", 400, "worksans-400.ttf"), ("Work Sans", 500, "worksans-500.ttf"),
            ("Work Sans", 600, "worksans-600.ttf"),
            ("JetBrains Mono", 400, "jbmono-400.ttf"), ("JetBrains Mono", 500, "jbmono-500.ttf"),
            ("JetBrains Mono", 600, "jbmono-600.ttf"),
        ]
    )

    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>낙폭계 — 코스피·코스닥 MDD 계기판</title>
<style>
{font_faces}

:root {{
  --bg: #eae1c6; --surface: #f8f2e0; --surface-2: #efe5c8; --border: #cebd8e; --border-soft: #ddcda2;
  --ink: #221d12; --ink-muted: #6c5f42; --ink-faint: #93855e; --accent: #1f3a5c; --accent-ink: #f8f2e0;
  --brass: #9c6a26; --calm: #3f6b49; --calm-soft: #dfe9d5; --watch: #8a6412; --watch-soft: #ece0b8;
  --correction: #9c531a; --correction-soft: #eeddbe; --alert: #922b21; --alert-soft: #ecd2c7;
  --shadow: 0 1px 0 rgba(34,29,18,0.1); --radius: 3px;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg: #131209; --surface: #1b1810; --surface-2: #242017; --border: #3c3524; --border-soft: #2b271b;
    --ink: #ece3c9; --ink-muted: #a7996f; --ink-faint: #766a49; --accent: #8aa9c9; --accent-ink: #131209;
    --brass: #cd9e51; --calm: #7fae82; --calm-soft: #202a1f; --watch: #d0ab4c; --watch-soft: #29230f;
    --correction: #d18e51; --correction-soft: #291f11; --alert: #cf6d5a; --alert-soft: #2a1811;
    --shadow: 0 1px 0 rgba(0,0,0,0.5);
  }}
}}
:root[data-theme="dark"] {{
  --bg: #131209; --surface: #1b1810; --surface-2: #242017; --border: #3c3524; --border-soft: #2b271b;
  --ink: #ece3c9; --ink-muted: #a7996f; --ink-faint: #766a49; --accent: #8aa9c9; --accent-ink: #131209;
  --brass: #cd9e51; --calm: #7fae82; --calm-soft: #202a1f; --watch: #d0ab4c; --watch-soft: #29230f;
  --correction: #d18e51; --correction-soft: #291f11; --alert: #cf6d5a; --alert-soft: #2a1811;
  --shadow: 0 1px 0 rgba(0,0,0,0.5);
}}
:root[data-theme="light"] {{
  --bg: #eae1c6; --surface: #f8f2e0; --surface-2: #efe5c8; --border: #cebd8e; --border-soft: #ddcda2;
  --ink: #221d12; --ink-muted: #6c5f42; --ink-faint: #93855e; --accent: #1f3a5c; --accent-ink: #f8f2e0;
  --brass: #9c6a26; --calm: #3f6b49; --calm-soft: #dfe9d5; --watch: #8a6412; --watch-soft: #ece0b8;
  --correction: #9c531a; --correction-soft: #eeddbe; --alert: #922b21; --alert-soft: #ecd2c7;
  --shadow: 0 1px 0 rgba(34,29,18,0.1);
}}
* {{ box-sizing: border-box; }}
body {{
  background: var(--bg); color: var(--ink); font-family: 'Work Sans', -apple-system, sans-serif;
  font-size: 15px; line-height: 1.55; padding: 0; margin: 0;
  background-image: linear-gradient(var(--border-soft) 1px, transparent 1px);
  background-size: 100% 32px; background-attachment: local;
}}
.wrap {{ max-width: 940px; margin: 0 auto; padding: 40px 24px 80px; }}
.masthead {{ display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 30px; padding-bottom: 20px; border-bottom: 2px solid var(--ink); }}
.masthead__id {{ display: flex; flex-direction: column; gap: 4px; }}
.masthead__eyebrow {{ font-family: 'JetBrains Mono', monospace; font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase; color: var(--brass); font-weight: 500; }}
.masthead__title {{ font-family: 'Zilla Slab', serif; font-weight: 700; font-size: clamp(30px, 4.6vw, 42px); letter-spacing: -0.01em; margin: 0; }}
.masthead__meta {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; color: var(--ink-muted); text-align: right; white-space: nowrap; }}
.status-note {{ display: flex; align-items: baseline; gap: 8px; font-size: 12.5px; color: var(--ink-muted); background: var(--calm-soft); border: 1px solid var(--border); border-radius: var(--radius); padding: 9px 14px; margin-bottom: 20px; }}
.status-note strong {{ color: var(--ink); font-weight: 600; }}
.status-note__dot {{ flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--calm); transform: translateY(-1px); }}
.gauge-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 24px; }}
@media (max-width: 620px) {{ .gauge-grid {{ grid-template-columns: 1fr; }} .masthead {{ flex-direction: column; align-items: flex-start; }} .masthead__meta {{ text-align: left; }} }}
.gauge-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 18px 20px 16px; box-shadow: var(--shadow); }}
.gauge-card__top {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }}
.gauge-card__label {{ font-family: 'Zilla Slab', serif; font-weight: 600; font-size: 16px; }}
.tier-chip {{ display: inline-flex; align-items: center; font-family: 'JetBrains Mono', monospace; font-size: 11px; font-weight: 600; padding: 3px 9px; border-radius: 100px; letter-spacing: 0.03em; }}
.tier-chip--sm {{ font-size: 10px; padding: 2px 7px; }}
.tier-chip--calm {{ background: var(--calm-soft); color: var(--calm); }}
.tier-chip--watch {{ background: var(--watch-soft); color: var(--watch); }}
.tier-chip--correction {{ background: var(--correction-soft); color: var(--correction); }}
.tier-chip--alert {{ background: var(--alert-soft); color: var(--alert); }}
.gauge-visual {{ position: relative; margin: 4px 0 2px; }}
.gauge-visual canvas {{ display: block; width: 100%; height: 168px; }}
.gauge-visual__readout {{ position: absolute; left: 0; right: 0; bottom: 6px; display: flex; flex-direction: column; align-items: center; pointer-events: none; }}
.gauge-visual__value {{ font-family: 'Zilla Slab', serif; font-weight: 700; font-size: 34px; line-height: 1; font-variant-numeric: tabular-nums; letter-spacing: -0.01em; }}
.gauge-visual__value small {{ font-size: 18px; font-weight: 500; color: var(--ink-muted); margin-left: 1px; }}
.gauge-visual__caption {{ font-family: 'JetBrains Mono', monospace; font-size: 10px; color: var(--ink-faint); letter-spacing: 0.04em; margin-top: 2px; }}
.gauge-card__facts {{ display: flex; gap: 22px; margin: 10px 0 12px; padding-top: 10px; border-top: 1px solid var(--border-soft); }}
.gauge-card__facts div {{ display: flex; flex-direction: column; gap: 2px; }}
.gauge-card__facts dt {{ font-size: 10.5px; color: var(--ink-faint); text-transform: uppercase; letter-spacing: 0.06em; }}
.gauge-card__facts dd {{ margin: 0; font-family: 'JetBrains Mono', monospace; font-size: 13px; font-variant-numeric: tabular-nums; }}
.zone-key {{ display: flex; flex-wrap: wrap; gap: 8px 14px; }}
.zone-key__item {{ font-family: 'JetBrains Mono', monospace; font-size: 10.5px; color: var(--ink-muted); display: inline-flex; align-items: center; }}
.zone-key__dot {{ display: inline-block; width: 7px; height: 7px; border-radius: 1px; margin-right: 5px; }}
.zone-key__dot--calm {{ background: var(--calm); }}
.zone-key__dot--watch {{ background: var(--watch); }}
.zone-key__dot--correction {{ background: var(--correction); }}
.zone-key__dot--alert {{ background: var(--alert); }}
.panel {{ background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 20px 22px 18px; margin-bottom: 18px; box-shadow: var(--shadow); }}
.panel__title {{ font-family: 'Zilla Slab', serif; font-weight: 600; font-size: 17px; margin: 0 0 2px; }}
.panel__desc {{ color: var(--ink-muted); font-size: 12.5px; margin: 0 0 14px; }}
.legend {{ display: flex; gap: 16px; font-family: 'JetBrains Mono', monospace; font-size: 11.5px; color: var(--ink-muted); margin-bottom: 10px; }}
.legend__dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 1px; margin-right: 5px; vertical-align: middle; }}
.chart-scroll {{ overflow-x: auto; }}
canvas#mddChart {{ display: block; width: 100%; height: 250px; }}
.range-tabs {{ display: flex; gap: 6px; margin-bottom: 12px; }}
.range-tabs button {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; background: var(--surface-2); color: var(--ink-muted); border: 1px solid var(--border); border-radius: 3px; padding: 5px 11px; cursor: pointer; }}
.range-tabs button:hover {{ color: var(--ink); }}
.range-tabs button.is-active {{ background: var(--accent); color: var(--accent-ink); border-color: var(--accent); font-weight: 600; }}
.range-tabs button:focus-visible {{ outline: 2px solid var(--brass); outline-offset: 2px; }}
table.readings {{ width: 100%; border-collapse: collapse; font-size: 13px; min-width: 480px; }}
table.readings th {{ text-align: left; font-family: 'JetBrains Mono', monospace; font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--ink-faint); font-weight: 500; padding: 0 10px 8px; border-bottom: 2px solid var(--ink); }}
table.readings td {{ padding: 7px 10px; border-bottom: 1px solid var(--border-soft); }}
table.readings td.num {{ font-variant-numeric: tabular-nums; }}
table.readings tr:last-child td {{ border-bottom: none; }}
.mono {{ font-family: 'JetBrains Mono', monospace; }}
.search-box {{ position: relative; }}
.search-box input {{ width: 100%; background: var(--surface-2); border: 1px solid var(--border); border-radius: 3px; color: var(--ink); font-family: 'JetBrains Mono', monospace; font-size: 14px; padding: 11px 14px; }}
.search-box input::placeholder {{ color: var(--ink-faint); }}
.search-box input:focus-visible {{ outline: 2px solid var(--brass); outline-offset: 1px; }}
.search-results {{ position: absolute; top: calc(100% + 6px); left: 0; right: 0; background: var(--surface); border: 1px solid var(--border); border-radius: 3px; box-shadow: 0 8px 24px rgba(34,29,18,0.22); max-height: 320px; overflow-y: auto; z-index: 5; display: none; }}
.search-results.is-open {{ display: block; }}
.search-result-item {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 9px 14px; cursor: pointer; border-bottom: 1px solid var(--border-soft); }}
.search-result-item:last-child {{ border-bottom: none; }}
.search-result-item:hover, .search-result-item.is-highlighted {{ background: var(--surface-2); }}
.search-result-item__name {{ font-size: 13.5px; font-weight: 500; }}
.search-result-item__ticker {{ font-family: 'JetBrains Mono', monospace; font-size: 11.5px; color: var(--ink-faint); }}
.search-empty {{ color: var(--ink-faint); font-size: 12.5px; padding: 14px; text-align: center; }}
.result-card {{ margin-top: 16px; border: 1px solid var(--border); border-left: 3px solid var(--accent); border-radius: var(--radius); padding: 18px 20px; background: var(--surface-2); display: none; }}
.result-card.is-visible {{ display: block; }}
.result-card__head {{ display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }}
.result-card__name {{ font-family: 'Zilla Slab', serif; font-weight: 600; font-size: 19px; }}
.result-card__ticker {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; color: var(--ink-faint); }}
.result-card__grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin-top: 14px; }}
@media (max-width: 620px) {{ .result-card__grid {{ grid-template-columns: repeat(2, 1fr); }} }}
.result-card__stat dt {{ font-size: 11px; color: var(--ink-faint); text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 3px; }}
.result-card__stat dd {{ margin: 0; font-family: 'JetBrains Mono', monospace; font-size: 15px; font-variant-numeric: tabular-nums; }}
.signal-chip {{ display: inline-flex; align-items: center; font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 100px; }}
.signal-chip--buy {{ background: var(--calm-soft); color: var(--calm); }}
.signal-chip--sell {{ background: var(--alert-soft); color: var(--alert); }}
.signal-chip--hold {{ background: var(--watch-soft); color: var(--watch); }}
.search-hint {{ color: var(--ink-faint); font-size: 12px; margin-top: 8px; }}
.methodology {{ color: var(--ink-muted); font-size: 13px; line-height: 1.7; margin-bottom: 18px; }}
.methodology:last-child {{ margin-bottom: 0; }}
.methodology strong {{ color: var(--ink); font-weight: 600; }}
.methodology p {{ margin: 0 0 10px; }}
.methodology p:last-child {{ margin-bottom: 0; }}
.methodology__h3 {{ font-family: 'Zilla Slab', serif; font-weight: 600; font-size: 13.5px; color: var(--brass); text-transform: uppercase; letter-spacing: 0.05em; margin: 0 0 8px; }}
.footer-note {{ color: var(--ink-faint); font-size: 12px; text-align: center; margin-top: 32px; font-family: 'JetBrains Mono', monospace; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="masthead">
    <div class="masthead__id">
      <span class="masthead__eyebrow">국내증시 낙폭 계기판</span>
      <h1 class="masthead__title">낙폭계</h1>
    </div>
    <div class="masthead__meta">코스피·코스닥 52주 고점 대비<br />{data_date} 시세 기준</div>
  </header>

  <div class="status-note">
    <span class="status-note__dot"></span>
    평일 장중 약 15분마다 자동 갱신됩니다. 마지막 갱신 <strong>{updated_str}</strong> (KST) &middot; 시세는 20분가량 지연될 수 있습니다.
  </div>

  <section class="gauge-grid">
    {gauge_card("KOSPI", "코스피", summary["KOSPI"])}
    {gauge_card("KOSDAQ", "코스닥", summary["KOSDAQ"])}
  </section>

  <section class="panel">
    <h2 class="panel__title">고점 대비 낙폭(MDD) 추이</h2>
    <p class="panel__desc">각 지수의 직전 52주 최고 종가 대비 낙폭을 일 단위로 보여줍니다.</p>
    <div class="legend">
      <span><span class="legend__dot" style="background:var(--accent)"></span>코스피</span>
      <span><span class="legend__dot" style="background:var(--ink-faint)"></span>코스닥</span>
    </div>
    <div class="range-tabs" role="tablist" aria-label="기간 선택">
      <button data-range="63" role="tab">3M</button>
      <button data-range="126" role="tab">6M</button>
      <button data-range="252" role="tab" class="is-active">1Y</button>
      <button data-range="9999" role="tab">전체</button>
    </div>
    <div class="chart-scroll">
      <canvas id="mddChart" width="1600" height="500" role="img" aria-label="코스피 코스닥 52주 고점대비 낙폭 추이 차트"></canvas>
    </div>
  </section>

  <section class="panel">
    <h2 class="panel__title">최근 20거래일 기록</h2>
    <p class="panel__desc">최신순 정렬</p>
    <div class="chart-scroll">
      <table class="readings">
        <thead><tr><th>날짜</th><th>코스피 MDD</th><th>구간</th><th>코스닥 MDD</th><th>구간</th></tr></thead>
        <tbody>{''.join(rows_html)}</tbody>
      </table>
    </div>
  </section>

  <section class="panel">
    <h2 class="panel__title">종목 검색</h2>
    <p class="panel__desc">코스피·코스닥 상장 종목 및 ETF {len(stock_data)}개 — 티커 또는 종목명으로 검색</p>
    <div class="search-box">
      <input type="text" id="stockSearchInput" placeholder="예: 삼성전자, 005930, KODEX&hellip;" autocomplete="off" aria-label="종목 검색" />
      <div class="search-results" id="stockSearchResults"></div>
    </div>
    <p class="search-hint">MDD와 매매신호(5일선/20일선/RSI 기반)를 함께 보여줍니다.</p>
    <div class="result-card" id="stockResultCard">
      <div class="result-card__head">
        <span class="result-card__name" id="rcName"></span>
        <span class="result-card__ticker" id="rcTicker"></span>
      </div>
      <div class="result-card__grid">
        <div class="result-card__stat"><dt>현재가</dt><dd id="rcPrice"></dd></div>
        <div class="result-card__stat"><dt>52주 고점</dt><dd id="rcHigh"></dd></div>
        <div class="result-card__stat"><dt>MDD</dt><dd id="rcMdd"></dd></div>
        <div class="result-card__stat"><dt>신호</dt><dd id="rcSignal"></dd></div>
      </div>
    </div>
  </section>

  <section class="panel">
    <h2 class="panel__title">읽는 법 &amp; 활용 가이드</h2>

    <h3 class="methodology__h3">MDD란</h3>
    <div class="methodology">
      <p><strong>MDD = (현재가 &divide; 직전 52주 최고 종가 &minus; 1) &times; 100.</strong> 고점 대비 지금 얼마나 빠졌는지를 나타냅니다. 코스피와 코스닥은 평소 변동성 차이가 커서 구간 기준선을 다르게 잡았습니다.</p>
      <p>구간 기준선은 낙폭의 크기를 한눈에 구분하려고 직접 정한 값이며, 통계적으로 검증한 임계치는 아닙니다.</p>
    </div>

    <h3 class="methodology__h3">계기판 보는 법</h3>
    <div class="methodology">
      <p>바늘이 <strong>오른쪽</strong>에 가까울수록 52주 고점에 근접한 상태, <strong>왼쪽</strong>에 가까울수록 고점 대비 많이 빠진 상태입니다. 색깔 구간은 정상 &rarr; 관심 &rarr; 조정 &rarr; 경계 순으로 위험도가 높아지며, 각 게이지 아래 범례에서 지수별 정확한 구간 기준을 확인할 수 있습니다.</p>
    </div>

    <h3 class="methodology__h3">검색 가능 범위</h3>
    <div class="methodology">
      <p>코스피·코스닥 상장 종목과 주요 ETF 중 거래대금이 일정 수준 이상인 <strong>{len(stock_data)}개</strong>를 검색할 수 있습니다. 티커(예: 005930), 영문명, 한글명 어느 쪽으로 검색해도 되며, 이 중 <strong>{n_named}개</strong>는 한글명이 매핑돼 있습니다. 최근 상장 종목, 거래대금이 매우 적은 소형주·스팩(SPAC), 관리종목 등은 목록에 없을 수 있습니다 &mdash; 찾는 종목이 안 나오면 티커로 다시 검색해 보세요.</p>
    </div>

    <h3 class="methodology__h3">투자에 활용하는 법</h3>
    <div class="methodology">
      <p><strong>1) 시장 국면 점검.</strong> 게이지가 경계 구간에 있으면 신규 매수 비중을 보수적으로 가져가고, 정상 구간이면 평소 전략을 유지하는 식으로 시장 전체 리스크를 가늠하는 용도로 참고할 수 있습니다.</p>
      <p><strong>2) 개별 종목 낙폭 확인.</strong> 관심 종목을 검색해 52주 고점 대비 낙폭과 매매신호(5일선/20일선/RSI 기반)를 함께 봅니다. 낙폭이 크다고 무조건 저점은 아니며 추세 이탈의 결과일 수도 있으므로, 신호는 보조지표로만 활용하고 기본적 분석과 병행하는 것을 권장합니다.</p>
      <p><strong>3) 지수·종목 교차 점검.</strong> 보유 종목의 MDD가 지수 MDD보다 훨씬 크게 벌어져 있다면 시장 전체 조정이 아니라 개별 종목 이슈일 가능성이 높다는 뜻이므로, 원인을 따로 확인해 보는 것이 좋습니다.</p>
      <p>&#8251; 이 도구는 정보 제공용이며 특정 종목의 매수·매도를 권유하지 않습니다. 투자 판단과 그 결과에 대한 책임은 이용자 본인에게 있습니다.</p>
    </div>
  </section>

  <p class="footer-note">데이터: Yahoo Finance(^KS11, ^KQ11) &middot; 장중 약 15분 간격 갱신(지연 시세) &middot; 정보 제공용이며 투자 권유가 아닙니다.</p>
</div>

<script>
// 열어 둔 화면도 새 데이터를 받도록 5분마다 새로고침 (검색 중이면 건너뜀)
setInterval(function() {{
  var q = document.getElementById('stockSearchInput');
  if (!document.hidden && q && !q.value) location.reload();
}}, 5 * 60 * 1000);

(function() {{
  var GAUGE_CONFIG = {{
    KOSPI:  {{ vMin: -60, zones: [[-60,-15,'alert'],[-15,-10,'correction'],[-10,-5,'watch'],[-5,0,'calm']] }},
    KOSDAQ: {{ vMin: -60, zones: [[-60,-20,'alert'],[-20,-14,'correction'],[-14,-9,'watch'],[-9,0,'calm']] }}
  }};
  var GAUGE_VALUES = {{ KOSPI: {summary["KOSPI"]["current_mdd"]}, KOSDAQ: {summary["KOSDAQ"]["current_mdd"]} }};

  function drawGauge(canvas, cfg, value) {{
    var ctx = canvas.getContext('2d');
    var W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    var styles = getComputedStyle(document.documentElement);
    function cv(name) {{ return styles.getPropertyValue(name).trim(); }}
    var colors = {{ calm: cv('--calm'), watch: cv('--watch'), correction: cv('--correction'), alert: cv('--alert'), tick: cv('--surface'), needle: cv('--ink'), pivot: cv('--brass') }};
    var cx = W / 2, cy = H * 0.9, r = Math.min(W * 0.42, H * 0.82);
    var thickness = r * 0.22;
    function angleFor(v) {{
      var t = (v - cfg.vMin) / (0 - cfg.vMin);
      t = Math.max(0, Math.min(1, t));
      return Math.PI + t * Math.PI;
    }}
    cfg.zones.forEach(function(z) {{
      var a0 = angleFor(z[0]), a1 = angleFor(z[1]);
      ctx.beginPath(); ctx.arc(cx, cy, r, a0, a1, false);
      ctx.lineWidth = thickness; ctx.strokeStyle = colors[z[2]]; ctx.lineCap = 'butt'; ctx.stroke();
    }});
    cfg.zones.forEach(function(z) {{
      var a = angleFor(z[1]);
      ctx.save();
      ctx.beginPath(); ctx.arc(cx, cy, r, a - 0.012, a + 0.012, false);
      ctx.lineWidth = thickness + 2; ctx.strokeStyle = colors.tick; ctx.stroke();
      ctx.restore();
    }});
    var a = angleFor(value);
    var nx = cx + Math.cos(a) * (r - thickness / 2 - 4);
    var ny = cy + Math.sin(a) * (r - thickness / 2 - 4);
    ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(nx, ny);
    ctx.lineWidth = 4; ctx.strokeStyle = colors.needle; ctx.lineCap = 'round'; ctx.stroke();
    ctx.beginPath(); ctx.arc(cx, cy, 9, 0, Math.PI * 2); ctx.fillStyle = colors.needle; ctx.fill();
    ctx.beginPath(); ctx.arc(cx, cy, 4, 0, Math.PI * 2); ctx.fillStyle = colors.pivot; ctx.fill();
  }}
  function drawAllGauges() {{
    Object.keys(GAUGE_CONFIG).forEach(function(key) {{
      var canvas = document.getElementById('gauge-' + key);
      if (canvas) drawGauge(canvas, GAUGE_CONFIG[key], GAUGE_VALUES[key]);
    }});
  }}
  drawAllGauges();
  window.addEventListener('resize', drawAllGauges);
  new MutationObserver(drawAllGauges).observe(document.documentElement, {{ attributes: true, attributeFilter: ['data-theme'] }});
}})();

(function() {{
  var DATA = {chart_json};
  function filterByRange(series, days) {{ if (days >= 9999) return series; return series.slice(-days); }}
  function draw(days) {{
    var canvas = document.getElementById('mddChart');
    var ctx = canvas.getContext('2d');
    var W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    var styles = getComputedStyle(document.documentElement);
    var inkFaint = styles.getPropertyValue('--ink-faint').trim() || '#93855e';
    var inkMuted = styles.getPropertyValue('--ink-muted').trim() || '#6c5f42';
    var borderSoft = styles.getPropertyValue('--border-soft').trim() || '#ddcda2';
    var accent = styles.getPropertyValue('--accent').trim() || '#1f3a5c';
    var kospi = filterByRange(DATA.KOSPI, days);
    var kosdaq = filterByRange(DATA.KOSDAQ, days);
    var padL = 56, padR = 20, padT = 20, padB = 34;
    var plotW = W - padL - padR, plotH = H - padT - padB;
    var allVals = kospi.concat(kosdaq).map(function(d) {{ return d.mdd; }});
    var minV = Math.min.apply(null, allVals.concat([-2]));
    var maxV = Math.max.apply(null, allVals.concat([2]));
    minV = Math.floor(minV / 5) * 5 - 2;
    maxV = Math.ceil(maxV / 5) * 5 + 2;
    function yFor(v) {{ return padT + (maxV - v) / (maxV - minV) * plotH; }}
    function xFor(i, n) {{ return padL + (n <= 1 ? 0 : i / (n - 1) * plotW); }}
    ctx.strokeStyle = borderSoft; ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.fillStyle = inkFaint; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    var step = 5;
    for (var v = Math.ceil(minV / step) * step; v <= maxV; v += step) {{
      var y = yFor(v);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillText(v + '%', padL - 8, y);
    }}
    if (0 >= minV && 0 <= maxV) {{
      ctx.strokeStyle = inkMuted; ctx.lineWidth = 1.2;
      var y0 = yFor(0);
      ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(W - padR, y0); ctx.stroke();
    }}
    ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    var n = kospi.length;
    if (n > 1) {{
      [0, Math.floor(n / 2), n - 1].forEach(function(i) {{ ctx.fillText(kospi[i].date.slice(0, 7), xFor(i, n), H - padB + 10); }});
    }}
    function drawLine(series, color, width) {{
      var n = series.length;
      if (n < 2) return;
      ctx.beginPath(); ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineJoin = 'round';
      series.forEach(function(d, i) {{
        var x = xFor(i, n), y = yFor(d.mdd);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }});
      ctx.stroke();
      var last = series[n - 1];
      var lx = xFor(n - 1, n), ly = yFor(last.mdd);
      ctx.beginPath(); ctx.arc(lx, ly, 3.5, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill();
    }}
    drawLine(kosdaq, inkMuted, 1.6);
    drawLine(kospi, accent, 2.2);
  }}
  var currentDays = 252;
  draw(currentDays);
  var buttons = document.querySelectorAll('.range-tabs button');
  buttons.forEach(function(btn) {{
    btn.addEventListener('click', function() {{
      buttons.forEach(function(b) {{ b.classList.remove('is-active'); }});
      btn.classList.add('is-active');
      currentDays = parseInt(btn.getAttribute('data-range'), 10);
      draw(currentDays);
    }});
  }});
  window.addEventListener('resize', function() {{ draw(currentDays); }});
  new MutationObserver(function() {{ draw(currentDays); }}).observe(document.documentElement, {{ attributes: true, attributeFilter: ['data-theme'] }});
}})();

(function() {{
  var STOCKS = {stock_json};
  var input = document.getElementById('stockSearchInput');
  var resultsBox = document.getElementById('stockSearchResults');
  var card = document.getElementById('stockResultCard');
  var highlighted = -1;
  var currentMatches = [];
  function signalMeta(signal) {{
    if (signal === '매수') return {{ cls: 'buy', label: '매수' }};
    if (signal === '매도') return {{ cls: 'sell', label: '매도' }};
    return {{ cls: 'hold', label: '유예' }};
  }}
  function displayName(s) {{ return s.name_kr || s.name; }}
  function renderResults(matches) {{
    currentMatches = matches;
    highlighted = -1;
    if (!matches.length) {{
      resultsBox.innerHTML = '<div class="search-empty">일치하는 종목이 없습니다</div>';
      resultsBox.classList.add('is-open');
      return;
    }}
    resultsBox.innerHTML = matches.slice(0, 8).map(function(s, i) {{
      var sub = s.name_kr ? s.name : '';
      return '<div class="search-result-item" data-idx="' + i + '">' +
        '<span class="search-result-item__name">' + displayName(s) +
        (sub ? ' <span class="search-result-item__ticker">(' + sub + ')</span>' : '') + '</span>' +
        '<span class="search-result-item__ticker">' + s.ticker + '</span>' +
        '</div>';
    }}).join('');
    resultsBox.classList.add('is-open');
  }}
  function showStock(s) {{
    document.getElementById('rcName').textContent = displayName(s);
    document.getElementById('rcTicker').textContent = s.ticker + (s.name_kr ? ' · ' + s.name : '');
    document.getElementById('rcPrice').textContent = s.price.toLocaleString('ko-KR');
    document.getElementById('rcHigh').textContent = s.high52.toLocaleString('ko-KR');
    var mddEl = document.getElementById('rcMdd');
    mddEl.textContent = (s.mdd > 0 ? '+' : '') + s.mdd.toFixed(1) + '%';
    var sigEl = document.getElementById('rcSignal');
    if (s.signal) {{
      var meta = signalMeta(s.signal);
      sigEl.innerHTML = '<span class="signal-chip signal-chip--' + meta.cls + '">' + meta.label + '</span>';
    }} else {{
      sigEl.innerHTML = '<span class="signal-chip signal-chip--hold">데이터 부족</span>';
    }}
    card.classList.add('is-visible');
    resultsBox.classList.remove('is-open');
    input.value = displayName(s);
  }}
  input.addEventListener('input', function() {{
    var q = input.value.trim().toLowerCase();
    if (!q) {{ resultsBox.classList.remove('is-open'); return; }}
    var matches = STOCKS.filter(function(s) {{
      return s.name.toLowerCase().indexOf(q) !== -1 ||
             (s.name_kr && s.name_kr.indexOf(q) !== -1) ||
             s.ticker.toLowerCase().indexOf(q) !== -1 ||
             s.ticker.replace(/\\.(KS|KQ)$/i, '').indexOf(q) !== -1;
    }});
    renderResults(matches);
  }});
  input.addEventListener('keydown', function(e) {{
    if (!resultsBox.classList.contains('is-open')) return;
    var items = resultsBox.querySelectorAll('.search-result-item');
    if (e.key === 'ArrowDown') {{ e.preventDefault(); highlighted = Math.min(highlighted + 1, items.length - 1); }}
    else if (e.key === 'ArrowUp') {{ e.preventDefault(); highlighted = Math.max(highlighted - 1, 0); }}
    else if (e.key === 'Enter') {{
      if (highlighted >= 0 && currentMatches[highlighted]) showStock(currentMatches[highlighted]);
      return;
    }} else if (e.key === 'Escape') {{ resultsBox.classList.remove('is-open'); return; }}
    else {{ return; }}
    items.forEach(function(el, i) {{ el.classList.toggle('is-highlighted', i === highlighted); }});
  }});
  resultsBox.addEventListener('click', function(e) {{
    var item = e.target.closest('.search-result-item');
    if (!item) return;
    var idx = parseInt(item.getAttribute('data-idx'), 10);
    if (currentMatches[idx]) showStock(currentMatches[idx]);
  }});
  document.addEventListener('click', function(e) {{
    if (!e.target.closest('.search-box')) resultsBox.classList.remove('is-open');
  }});
}})();
</script>
</body>
</html>
"""
    return html


def main():
    print("1/3 지수 MDD 데이터 수집 중...")
    summary = build_index_data()
    print(f"   KOSPI {summary['KOSPI']['current_mdd']}%  KOSDAQ {summary['KOSDAQ']['current_mdd']}%")

    print("2/3 종목 유니버스 + 신호 + 한글명 수집 중...")
    stock_data = build_stock_data()
    print(f"   {len(stock_data)}개 종목")
    # 수집이 크게 실패하면 배포를 중단해 직전 페이지를 유지
    if len(stock_data) < 200:
        raise SystemExit(f"종목 수집 실패로 중단: {len(stock_data)}개")

    print("3/3 HTML 조립 중...")
    html = render_html(summary, stock_data)
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "index.html").write_text(html, encoding="utf-8")
    print(f"완료: {DOCS / 'index.html'} ({len(html)} chars)")


if __name__ == "__main__":
    main()
