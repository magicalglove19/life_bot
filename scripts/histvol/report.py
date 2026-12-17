"""콘솔 표 + 웹(HTML) 리포트."""

from __future__ import annotations

import json
import math
import os
import webbrowser
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from . import detect
from .config import Config


# --------------------------------------------------------------------------
# 콘솔
# --------------------------------------------------------------------------
def _pct(x, signed=True):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x:+.1%}" if signed else f"{x:.0%}"


def print_setups(df: pd.DataFrame) -> None:
    """오늘 유효한 매수 타점이 있는 종목."""
    hit = df[df["setup"] != ""] if not df.empty else df
    print(f"\n🎯 오늘의 매수 타점 - {len(hit)}종목")
    if hit.empty:
        print("  (오늘 조건을 만족한 타점 없음 - 아래 단계별 목록에서 대기 종목을 관찰하세요)")
        return
    print(f"  {'종목':<14}{'타점':<22}{'위험':<5}{'발생일':<12}{'진입(현재가)':>11}"
          f"{'손절':>10}{'손실폭':>8}{'목표':>11}{'수익폭':>8}{'손익비':>7}")
    for r in hit.itertuples():
        name = f"{r.name}"[:9]
        tgt = "추세추종" if pd.isna(r.setup_target) else f"{r.setup_target:,.0f}"
        up = "-" if pd.isna(r.setup_target) else _pct(r.setup_target / r.close - 1)
        rr = "-" if pd.isna(r.setup_rr) else f"{r.setup_rr:.1f}"
        gap = "  ⚠데이터" if r.price_gap else ""
        print(f"  {name:<10}{r.code:<7}{r.setup:<20}{r.setup_risk:<5}{r.setup_date:<12}{r.close:>11,.0f}"
              f"{r.setup_stop:>10,.0f}{_pct(r.setup_stop / r.close - 1):>8}{tgt:>11}{up:>8}{rr:>7}{gap}")
        if " / " in r.setup_all or "(" in r.setup_all:
            print(f"  {'':<17}└ 동시 발생: {r.setup_all}")


def print_status(df: pd.DataFrame, limit: int = 40) -> None:
    if df.empty:
        print("  (해당 종목 없음)")
        return
    for stage, grp in df.groupby("stage", sort=False):
        print(f"\n■ {detect.STAGES[stage]}  - {len(grp)}종목")
        print(f"  {'종목':<14}{'신호':<24}{'신호일':<12}{'경과':>5} {'현재가':>10} "
              f"{'150일선':>8}{'200일선':>8} {'바닥손절':>10}{'목표(고점)':>11}{'손익비':>7}  타점")
        for r in grp.head(limit).itertuples():
            name = f"{r.name}"[:9]
            rr = "-" if pd.isna(r.rr) else f"{r.rr:.1f}"
            warn = (" !" if r.close < r.stop else "") + (" *" if r.broke_low_before else "") \
                + (" ⚠" if r.price_gap else "")
            print(f"  {name:<10}{r.code:<7}{r.signal:<22}{r.signal_date:<12}{r.months_since:>4.0f}m "
                  f"{r.close:>10,.0f} {_pct(r.dist150):>8}{_pct(r.dist200):>8} "
                  f"{r.stop:>10,.0f}{r.target:>11,.0f}{rr:>7}{warn}  {('🎯 ' + r.setup) if r.setup else ''}")
    print("\n  * = 신호 이후 한 번 스파이크 저점(-5%)을 주봉 종가로 이탈했다가 회복한 종목")
    print("  ! = 현재가가 손절가(스파이크 저점 -5%) 아래 - 이번 주 종가도 아래면 무효")
    if df["price_gap"].any():
        print("  ⚠ = 최근 1년 안에 하루 ±30% 넘는 가격 불연속(감자·액면변경 의심) - 이평선이 왜곡됐을 수 있음")


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------
def _r(x, nd=0):
    if x is None:
        return None
    try:
        if isinstance(x, (float, np.floating)) and (math.isnan(x) or math.isinf(x)):
            return None
    except TypeError:
        pass
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return round(float(x), nd)
    return x


def chart_payload(daily: pd.DataFrame, events: List[detect.Event], cfg: Config,
                  years: Optional[float] = 12, tf: str = "W",
                  marks: Optional[List[dict]] = None) -> dict:
    d = detect.add_ma(daily, (50,) + tuple(cfg.ma_periods))
    if years:
        d = d.loc[d.index[-1] - pd.DateOffset(years=years):]
    bars = detect.resample(d, tf)
    p150, p200 = cfg.ma_periods
    ma = d[["ma50", f"ma{p150}", f"ma{p200}"]].reindex(bars.index)
    nd = 0 if bars["close"].median() >= 100 else 2
    return {
        "t": [x.strftime("%Y-%m-%d") for x in bars.index],
        "o": [_r(v, nd) for v in bars["open"]], "h": [_r(v, nd) for v in bars["high"]],
        "l": [_r(v, nd) for v in bars["low"]], "c": [_r(v, nd) for v in bars["close"]],
        "v": [_r(v) for v in bars["volume"]],
        "ma50": [_r(v, nd) for v in ma["ma50"]],
        "ma150": [_r(v, nd) for v in ma[f"ma{p150}"]],
        "ma200": [_r(v, nd) for v in ma[f"ma{p200}"]],
        "events": [{"start": e.start.strftime("%Y-%m-%d"), "end": e.end.strftime("%Y-%m-%d"),
                    "anchor": e.anchor.strftime("%Y-%m-%d"), "label": e.label(),
                    "low": _r(e.spike_low * (1 - cfg.invalid_below_low), nd), "peak": _r(e.peak, nd)}
                   for e in events if not years or e.end >= d.index[0]],
        "marks": [{**m, "price": _r(m["price"], nd)} for m in (marks or [])
                  if not years or m["date"] >= d.index[0].strftime("%Y-%m-%d")],
    }


def _clean_row(row: dict) -> dict:
    return {k: _r(v, 4) for k, v in row.items()}


def write_html(path: str, title: str, subtitle: str, criteria: str,
               rows: List[dict], charts: Dict[str, dict], mode: str = "screen",
               open_browser: bool = True) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    from .setups import SETUPS
    payload = {"title": title, "subtitle": subtitle, "criteria": criteria, "mode": mode,
               "stages": detect.STAGES, "setup_colors": {k: v["color"] for k, v in SETUPS.items()}, "rows": [_clean_row(r) for r in rows], "charts": charts}
    html = _TEMPLATE.replace("__TITLE__", title).replace(
        "__DATA__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html)
    if open_browser:
        try:
            webbrowser.open("file://" + os.path.abspath(path))
        except Exception:                                   # noqa: BLE001
            pass
    return path


_TEMPLATE = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<script src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js"></script>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1b1b1f;--mute:#6b6b76;--line:#e4e4e0;--accent:#2f5bea;
--up:#d63a3a;--down:#2a64d6;--spike:#f08c00;--ma50:#c9a227;--ma150:#8e44ad;--ma200:#16a085;
--s-PULLBACK:#e8f5e9;--s-PULLBACK-ink:#1b7a2f;--s-BELOW:#fff6e0;--s-BELOW-ink:#9a6400;
--s-RUNNING:#eaf0ff;--s-RUNNING-ink:#2f5bea;--s-DONE:#efefef;--s-DONE-ink:#666;--s-INVALID:#fdecec;--s-INVALID-ink:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#131316;--card:#1c1c21;--ink:#ececf1;--mute:#9a9aa6;--line:#2c2c33;
--accent:#7c9cff;--up:#ff6b6b;--down:#5b9bff;--s-PULLBACK:#15301b;--s-PULLBACK-ink:#7ddc8f;--s-BELOW:#33280f;--s-BELOW-ink:#f2c265;
--s-RUNNING:#1a2440;--s-RUNNING-ink:#9db4ff;--s-DONE:#26262b;--s-DONE-ink:#aaa;--s-INVALID:#3a1a1a;--s-INVALID-ink:#ff9a92}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Pretendard",sans-serif}
.wrap{max-width:1400px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mute);margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:14px}
pre.crit{margin:0;white-space:pre-wrap;font:12.5px/1.6 ui-monospace,Menlo,monospace;color:var(--mute)}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
.chip{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:999px;padding:5px 12px;cursor:pointer;font-size:13px}
.chip.on{border-color:var(--accent);color:var(--accent);font-weight:600}
input.q{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:8px;padding:6px 10px;font-size:13px;min-width:180px}
.tbl{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px;white-space:nowrap}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:right}th{position:sticky;top:0;background:var(--card);color:var(--mute);font-weight:600;cursor:pointer;user-select:none}
td.l,th.l{text-align:left}tr.row{cursor:pointer}tr.row:hover{background:color-mix(in srgb,var(--accent) 6%,transparent)}
tr.sel{background:color-mix(in srgb,var(--accent) 12%,transparent)!important}
.badge{display:inline-block;border-radius:6px;padding:1px 7px;font-size:12px;font-weight:600}
.pos{color:var(--up)}.neg{color:var(--down)}.mute{color:var(--mute)}
#chartbox{display:none}#chart{height:560px}.chead{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.chead h2{margin:0;font-size:18px}.kv{display:flex;gap:18px;flex-wrap:wrap;color:var(--mute);font-size:13px;margin:6px 0 4px}.kv b{color:var(--ink)}
.tf button{border:1px solid var(--line);background:var(--card);color:var(--ink);padding:3px 10px;border-radius:6px;cursor:pointer}
.tf button.on{border-color:var(--accent);color:var(--accent)}
.note{color:var(--mute);font-size:12.5px;margin-top:10px}
@media (max-width:700px){#chart{height:420px}}
</style></head><body><div class="wrap">
<h1 id="title"></h1><p class="sub" id="subtitle"></p>
<div class="card"><pre class="crit" id="criteria"></pre></div>
<div class="card" id="chartbox"><div class="chead"><h2 id="cname"></h2>
<div class="tf"><button data-log="1" class="on">로그</button><button data-log="0">선형</button></div></div>
<div class="kv" id="ckv"></div><div id="chart"></div>
<div class="note">▲ = 매수 타점 발생일(핵심눌림·박스하단·회복초입·50일눌림·전고돌파) · 빨간 실선 = 타점 손절 · 초록 실선 = 타점 목표 · 주황 막대/음영 = 역사적 거래량 · 빨간 점선 = 바닥 손절(스파이크 저점 -5%) · 회색 점선 = 직전 고점 · 보라 150일선 · 초록 200일선 · 50일선은 범례에서 켜기</div></div>
<div class="chips" id="chips"></div>
<div class="card tbl"><table id="tbl"><thead></thead><tbody></tbody></table></div>
<p class="note">투자 판단의 참고용 도구입니다. 매수·매도 결정과 결과에 대한 책임은 본인에게 있습니다.</p>
</div>
<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
$('#title').textContent = D.title; $('#subtitle').textContent = D.subtitle; $('#criteria').textContent = D.criteria;
document.title = D.title;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const fmt = (v, nd=0) => v==null ? '-' : Number(v).toLocaleString('ko-KR',{maximumFractionDigits:nd,minimumFractionDigits:nd});
const pct = (v, sign=true) => v==null ? '<span class=mute>-</span>' : `<span class="${v>0?'pos':v<0?'neg':''}">${sign&&v>0?'+':''}${(v*100).toFixed(1)}%</span>`;
const SETUP_COLOR = D.setup_colors || {};
const badge = s => `<span class=badge style="background:var(--s-${s});color:var(--s-${s}-ink)">${D.stages[s]||s}</span>`;

const COLS = D.mode === 'screen' ? [
  ['name','종목','l',r=>`<b>${r.name}</b> <span class=mute>${r.code}</span>`+(r.price_gap?' <span class=neg title="최근 1년 하루 ±30% 넘는 가격 불연속(감자·액면변경 의심)">⚠데이터</span>':'')],
  ['setup','🎯 매수 타점','l',r=>r.setups&&r.setups.length?r.setups.map(x=>`<span class=badge title="${x.note||''} 발생 ${x.date}" style="background:${SETUP_COLOR[x.key]}22;color:${SETUP_COLOR[x.key]}">${x.name}${x.note?' · '+x.note:''}</span>`).join(' '):'<span class=mute>-</span>'],
  ['setup_risk','위험','l',r=>r.setup_risk||''],
  ['setup_stop','타점 손절','',r=>r.setup?fmt(r.setup_stop)+' '+pct(r.setup_stop/r.close-1):'<span class=mute>-</span>'],
  ['setup_target','타점 목표','',r=>!r.setup?'<span class=mute>-</span>':r.setup_target==null?'<span class=mute>추세추종</span>':fmt(r.setup_target)+' '+pct(r.setup_target/r.close-1)],
  ['setup_rr','타점 손익비','',r=>r.setup_rr==null?'<span class=mute>-</span>':`<b>${r.setup_rr.toFixed(1)}</b>`],
  ['stage','단계','l',r=>badge(r.stage)],
  ['signal','신호','l',r=>r.signal],
  ['signal_date','신호일','l',r=>r.signal_date],
  ['months_since','경과(월)','',r=>fmt(r.months_since,0)],
  ['drawdown','고점대비','',r=>pct(-r.drawdown)],
  ['vol_multiple','거래량배수','',r=>fmt(r.vol_multiple,1)+'x'],
  ['close','현재가','',r=>fmt(r.close)],
  ['dist150','150일선','',r=>pct(r.dist150)],
  ['dist200','200일선','',r=>pct(r.dist200)+(r.ma200_rising==null?'':r.ma200_rising?' ↗':' ↘')],
  ['stop','바닥 손절','',r=>fmt(r.stop)],
  ['target','직전 고점','',r=>fmt(r.target)],
  ['rr','바닥 손익비','',r=>r.close<r.stop?'<span class=neg title="현재가가 손절가 아래">저점아래</span>':r.rr==null?'<span class=mute>-</span>':`<b>${r.rr.toFixed(1)}</b>`],
  ['broke_low_before','저점이탈이력','',r=>r.broke_low_before?'<span class=mute title="신호 후 스파이크 저점을 이탈했다가 회복">있음</span>':''],
  ['marcap_eok','시총(억)','',r=>fmt(r.marcap_eok)],
  ['industry','업종','l',r=>`<span class=mute>${r.industry||''}</span>`],
] : [
  ['name','종목','l',r=>`<b>${r.name}</b> <span class=mute>${r.code}</span>`],
  ['start','이벤트 구간','l',r=>`${r.start} ~ ${r.end}`],
  ['label','신호','l',r=>r.label],
  ['max_24m','24개월 최대','',r=>pct(r.max_24m)],
  ['setup','타점','l',r=>r.key?`<span class=badge style="background:${SETUP_COLOR[r.key]}22;color:${SETUP_COLOR[r.key]}">${r.setup}</span>`:'<span class=mute>타점 없음</span>'],
  ['risk','위험','l',r=>r.risk||''],
  ['entry_date','진입일','l',r=>r.entry_date||''],
  ['entry','진입가','',r=>fmt(r.entry)],
  ['stop','손절','',r=>fmt(r.stop)],
  ['target','목표','',r=>r.key&&r.target==null?'<span class=mute>추세추종</span>':fmt(r.target)],
  ['outcome','결과','l',r=>r.outcome||''],
  ['ret','수익','',r=>pct(r.ret)],
  ['max_gain','보유중 최대','',r=>pct(r.max_gain)],
  ['hold_days','보유일','',r=>fmt(r.hold_days)],
];

let rows = D.rows.slice(), sortKey = null, sortDir = 1, filt = 'ALL', sel = null, useLog = true, q = '';
function chips(){
  if (D.mode !== 'screen') { $('#chips').innerHTML = ''; return; }
  const cnt = {SETUP: D.rows.filter(r=>r.setup).length}; D.rows.forEach(r => cnt[r.stage]=(cnt[r.stage]||0)+1);
  const keys = ['ALL', 'SETUP', ...Object.keys(D.stages).filter(k=>cnt[k])];
  const label = k => k==='ALL'?'전체':k==='SETUP'?'🎯 오늘 타점':D.stages[k];
  $('#chips').innerHTML = keys.map(k=>`<button class="chip ${filt===k?'on':''}" data-k="${k}">${label(k)} ${k==='ALL'?D.rows.length:cnt[k]}</button>`).join('')
    + `<input class=q placeholder="종목명/코드 검색" value="${q}">`;
  $('#chips').querySelectorAll('.chip').forEach(b=>b.onclick=()=>{filt=b.dataset.k;render();});
  const inp = $('#chips input'); inp.oninput = ()=>{q=inp.value; renderBody();};
}
function renderHead(){
  $('#tbl thead').innerHTML = '<tr>'+COLS.map(c=>`<th class="${c[2]}" data-k="${c[0]}">${c[1]}${sortKey===c[0]?(sortDir>0?' ▲':' ▼'):''}</th>`).join('')+'</tr>';
  $('#tbl thead').querySelectorAll('th').forEach(th=>th.onclick=()=>{const k=th.dataset.k; sortDir = sortKey===k? -sortDir : -1; sortKey=k; render();});
}
function renderBody(){
  let rs = rows.filter(r => filt==='ALL' || (filt==='SETUP' ? !!r.setup : r.stage===filt));
  if (q) rs = rs.filter(r => (r.name||'').includes(q) || (r.code||'').includes(q));
  if (sortKey) rs.sort((a,b)=>{const x=a[sortKey],y=b[sortKey]; if(x==null) return 1; if(y==null) return -1; return (x>y?1:x<y?-1:0)*sortDir;});
  $('#tbl tbody').innerHTML = rs.map((r,i)=>`<tr class="row ${sel===r._id?'sel':''}" data-i="${r._id}">`+COLS.map(c=>`<td class="${c[2]}">${c[3](r)}</td>`).join('')+'</tr>').join('');
  $('#tbl tbody').querySelectorAll('tr').forEach(tr=>tr.onclick=()=>show(+tr.dataset.i));
}
function render(){ chips(); renderHead(); renderBody(); }
rows.forEach((r,i)=>r._id=i);

function show(i, scroll=true){
  sel = i; const r = rows[i]; const C = D.charts[r.code]; renderBody();
  if (!C) return;
  $('#chartbox').style.display='block';
  $('#cname').innerHTML = `${r.name} <span class=mute style="font-size:14px">${r.code} · 주봉</span>`;
  $('#ckv').innerHTML = D.mode==='screen'
    ? (r.setup
        ? `<span>🎯 <b>${r.setup_all}</b></span><span>진입(현재가) <b>${fmt(r.close)}</b></span><span>손절 <b>${fmt(r.setup_stop)}</b> ${pct(r.setup_stop/r.close-1)}</span><span>목표 <b>${r.setup_target==null?'추세추종':fmt(r.setup_target)}</b></span><span>손익비 <b>${r.setup_rr==null?'-':r.setup_rr.toFixed(1)}</b></span><span>${badge(r.stage)}</span>`
        : `<span>${badge(r.stage)}</span><span>신호 <b>${r.signal}</b> (${r.signal_date})</span><span>현재가 <b>${fmt(r.close)}</b></span><span>바닥 손절 <b>${fmt(r.stop)}</b></span><span>직전 고점 <b>${fmt(r.target)}</b></span><span class=mute>오늘 타점 없음</span>`)
    : `<span>신호 <b>${r.label}</b></span><span>타점 <b>${r.setup||'없음'}</b></span><span>진입 <b>${r.entry_date||'-'}</b> ${fmt(r.entry)}</span><span>결과 <b>${r.outcome||'-'}</b> ${pct(r.ret)}</span>`;
  draw(C, r);
  if (scroll) $("#chartbox").scrollIntoView({behavior:"smooth", block:"start"});
}
function draw(C, r){
  const inEv = C.t.map(t => C.events.some(e => t >= e.start && t <= e.end));
  const up = css('--up'), dn = css('--down'), sp = css('--spike');
  const traces = [
    {type:'candlestick', x:C.t, open:C.o, high:C.h, low:C.l, close:C.c, name:'주가', increasing:{line:{color:up,width:1}}, decreasing:{line:{color:dn,width:1}}, yaxis:'y'},
    {type:'scatter', mode:'lines', x:C.t, y:C.ma50, name:'50일선', line:{color:css('--ma50'),width:1}, yaxis:'y', visible:'legendonly'},
    {type:'scatter', mode:'lines', x:C.t, y:C.ma150, name:'150일선', line:{color:css('--ma150'),width:1.4}, yaxis:'y'},
    {type:'scatter', mode:'lines', x:C.t, y:C.ma200, name:'200일선', line:{color:css('--ma200'),width:1.8}, yaxis:'y'},
    ...Object.values((C.marks||[]).reduce((g,m)=>{(g[m.key]=g[m.key]||{type:'scatter',mode:'markers',x:[],y:[],text:[],hovertemplate:'%{text}<extra></extra>',name:'▲'+m.label,marker:{symbol:'triangle-up',size:11,color:m.color,line:{width:1,color:'#fff'}},yaxis:'y'}); g[m.key].x.push(m.date); g[m.key].y.push(m.price*0.94); g[m.key].text.push(`▲ ${m.label} ${m.date}`); return g;},{})),
    {type:'bar', x:C.t, y:C.v, name:'거래량', marker:{color:C.t.map((t,k)=>inEv[k]?sp:'rgba(128,128,140,.45)')}, yaxis:'y2'},
  ];
  const shapes = C.events.map(e=>({type:'rect', xref:'x', yref:'paper', x0:e.start, x1:e.end, y0:0, y1:1, fillcolor:sp, opacity:.12, line:{width:0}}));
  const ann = C.events.map(e=>({x:e.anchor, y:1, yref:'paper', text:e.label, showarrow:false, font:{size:10,color:sp}, yanchor:'bottom'}));
  let focus = D.mode==='screen' ? C.events.find(e=>e.anchor===r.signal_date) : C.events.find(e=>e.start===r.start);
  const ss = D.mode==='screen' ? r.setup_stop : r.stop, st = D.mode==='screen' ? r.setup_target : r.target;
  let x0s = D.mode==='screen' ? r.setup_date : r.entry_date;
  if (x0s && D.mode==='screen'){ const t0 = new Date(x0s); t0.setMonth(t0.getMonth()-4); x0s = t0.toISOString().slice(0,10); }
  if (x0s && ss){
    const x1 = C.t[C.t.length-1];
    shapes.push({type:'line', xref:'x', yref:'y', x0:x0s, x1, y0:ss, y1:ss, line:{color:up,width:2}});
    if (st) shapes.push({type:'line', xref:'x', yref:'y', x0:x0s, x1, y0:st, y1:st, line:{color:css('--ma200'),width:2}});
  }
  if (focus){
    const x0 = focus.start, x1 = C.t[C.t.length-1];
    shapes.push({type:'line', xref:'x', yref:'y', x0, x1, y0:focus.low, y1:focus.low, line:{color:up,dash:'dot',width:1.5}});
    shapes.push({type:'line', xref:'x', yref:'y', x0, x1, y0:focus.peak, y1:focus.peak, line:{color:'#888',dash:'dot',width:1.5}});
  }
  const ink = css('--ink'), line = css('--line');
  const xaxis = {rangeslider:{visible:false}, gridcolor:line, type:'date'};
  if (D.mode === 'screen' && focus){
    const d0 = new Date(focus.start); d0.setMonth(d0.getMonth()-12);
    const d1 = new Date(C.t[C.t.length-1]); d1.setMonth(d1.getMonth()+2);
    xaxis.range = [d0.toISOString().slice(0,10), d1.toISOString().slice(0,10)];
  }
  if (D.mode !== 'screen' && focus){
    const y = s => new Date(s).getFullYear();
    xaxis.range = [`${y(focus.start)-3}-01-01`, `${Math.min(y(focus.end)+4, y(C.t[C.t.length-1])+1)}-01-01`];
  }
  // x 범위를 좁혔으면 y 축도 보이는 구간에 맞춘다
  const yfit = {price:{}, vol:{}};
  if (xaxis.range){
    const [a,b] = xaxis.range; let lo=Infinity, hi=0, vmax=0;
    C.t.forEach((t,k)=>{ if(t>=a && t<=b){ lo=Math.min(lo,C.l[k]); hi=Math.max(hi,C.h[k]); vmax=Math.max(vmax,C.v[k]); }});
    [ss, st].forEach(x=>{ if(x){ lo=Math.min(lo,x); hi=Math.max(hi,x); }});
    if (hi>0 && lo<Infinity){
      lo*=0.9; hi*=1.05;
      yfit.price = {range: useLog ? [Math.log10(lo), Math.log10(hi)] : [lo, hi], autorange:false};
      yfit.vol = {range:[0, vmax*1.05], autorange:false};
    }
  }
  Plotly.react('chart', traces, {
    margin:{l:60,r:20,t:24,b:30}, paper_bgcolor:'rgba(0,0,0,0)', plot_bgcolor:'rgba(0,0,0,0)', font:{color:ink,size:11},
    showlegend:true, legend:{orientation:'h', y:1.08, x:0},
    xaxis,
    yaxis:{domain:[0.28,1], type:useLog?'log':'linear', gridcolor:line, tickformat:',.0f', ...yfit.price},
    yaxis2:{domain:[0,0.22], gridcolor:line, tickformat:'.2s', ...yfit.vol},
    shapes, annotations:ann, hovermode:'x unified',
  }, {responsive:true, displaylogo:false});
}
document.querySelectorAll('.tf button').forEach(b=>b.onclick=()=>{useLog=b.dataset.log==='1';document.querySelectorAll('.tf button').forEach(x=>x.classList.toggle('on',x===b)); if(sel!=null) draw(D.charts[rows[sel].code], rows[sel]);});
render();
if (rows.length) show(0, false);
</script></body></html>
"""
