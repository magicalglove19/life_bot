"""
매수 타점
---------
'바닥권 역사적 거래량'이 확인된 종목에서, 이벤트 이후 차트 흐름별 진입 시점을 판정한다.

 key       타점                      조건 요약                                             손절 / 목표
 core      ★150~200일선 눌림 (핵심)   스파이크 후 상승 -> 고점 대비 12%+ 조정 -> 150/200일선  스파이크 저점 -5% / 직전 고점
                                     -10%~+5% 구간 진입
 box       200일선 아래 박스 하단      200일선 아래 60일 박스(폭 8~35%)의 하단 25%            박스 하단 -5% / 박스 상단
 reclaim   200일선 회복 초입          200일선 +3% 위로 강하게 올라탄 뒤 15일 안에(200일선 +15% 이내) 200일선 -3% / 직전 고점
                                     '거래량 마른 음봉' 또는 '그 음봉을 먹는 양봉'
 ma50      50일선 눌림               50일선>200일선, 60일 고점 대비 10%+ 조정 후 50일선 ±3%   50일선 -7% / 60일 고점
 breakout  전고점 돌파                60일+ 못 넘던 1년 고점을 2배 거래량으로 종가 돌파          전고점 -7% / 없음(200일선 이탈 시 청산)

위험도: 바닥권 눌림(core, box) < 초입·50일선(reclaim, ma50) < 돌파(breakout)
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import Config
from .detect import Event, week_end_close

SETUPS: "OrderedDict[str, dict]" = OrderedDict(
    core={"name": "★150~200일선 눌림", "short": "핵심눌림", "risk": "낮음", "color": "#1b9e45"},
    box={"name": "200일선 아래 박스 하단", "short": "박스하단", "risk": "낮음", "color": "#0e8a8a"},
    reclaim={"name": "200일선 회복 초입", "short": "회복초입", "risk": "중간", "color": "#2f5bea"},
    ma50={"name": "50일선 눌림", "short": "50일눌림", "risk": "중간", "color": "#8e44ad"},
    breakout={"name": "전고점 돌파", "short": "전고돌파", "risk": "높음", "color": "#d63a3a"},
)
PRIORITY = {k: i for i, k in enumerate(SETUPS)}
# 캔들/돌파처럼 '하루' 발생하는 타점은 며칠간 유효한 것으로 본다
VALID_DAYS = {"reclaim": 3, "breakout": 5}


def indicators(daily: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """종목당 한 번만 계산하는 지표들."""
    d = daily.copy()
    c, h, l, v = d["close"], d["high"], d["low"], d["volume"]
    for p in (50, 150, 200):
        d[f"ma{p}"] = c.rolling(p, min_periods=p).mean()
    d["vol20"] = v.rolling(20).mean().shift(1)
    d["vol50"] = v.rolling(50).mean().shift(1)
    d["wclose"] = week_end_close(d)
    n = cfg.box_days
    d["box_hi"] = h.rolling(n).max()
    d["box_lo"] = l.rolling(n).min()
    d["box_maxc"] = c.rolling(n).max()
    d["box_start"] = pd.Series(d.index, index=d.index).shift(n - 1)
    d["hi60c"] = c.rolling(60).max()
    d["hi60"] = h.rolling(60).max()
    d["hh250"] = h.shift(1).rolling(250, min_periods=120).max()
    d["hh_recent"] = h.shift(1).rolling(cfg.breakout_base_days).max()
    # 가격제한폭(±30%)을 넘는 하루 변동 = 감자·액면변경 등이 수정주가에 반영 안 된 불연속
    prev = c.shift(1)
    d["jump"] = ((c / prev - 1).abs() > 0.305) | ((d["open"] / prev - 1).abs() > 0.305)
    d["below200_recent"] = (c < d["ma200"]).astype(float).rolling(20).max().shift(1)
    return d


def signals(ind: pd.DataFrame, ev: Event, cfg: Config) -> pd.DataFrame:
    """이벤트 이후 살아있는 구간의 날짜별 타점 발생 여부와 손절/목표가."""
    end = ev.end + pd.DateOffset(months=cfg.recent_months)
    w = ind.loc[ev.end + pd.Timedelta(days=1):end]
    out = pd.DataFrame(index=w.index)
    if w.empty:
        return out
    c, o, v = w["close"], w["open"], w["volume"]
    ma50, ma150, ma200 = w["ma50"], w["ma150"], w["ma200"]
    floor = ev.spike_low * (1 - cfg.invalid_below_low)
    broken = (w["wclose"] < floor).cummax()                 # 스파이크 저점 이탈 -> 이후 무효
    reached = (w["high"] >= ev.peak).cummax()                # 직전 고점 도달 -> 바닥 신호 소진
    above_floor = c >= floor                                 # 지금 가격도 스파이크 저점 -5% 위
    alive = ~broken & ~reached & above_floor
    max_since = ind.loc[ev.start:end, "close"].cummax().reindex(w.index)

    # ★ 150~200일선 눌림 (핵심)
    z150 = (c / ma150 - 1).between(cfg.zone_below, cfg.zone_above)
    z200 = (c / ma200 - 1).between(cfg.zone_below, cfg.zone_above)
    out["core"] = (z150 | z200) & (c <= max_since * (1 - cfg.core_min_pullback)) & alive
    out["core_stop"] = np.clip(floor, c * (1 - cfg.max_stop_gap), c * (1 - cfg.min_stop_gap))
    out["core_target"] = ev.peak

    # 200일선 아래 박스 하단
    width = w["box_hi"] / w["box_lo"] - 1
    pos = (c - w["box_lo"]) / (w["box_hi"] - w["box_lo"])
    out["box"] = (width.between(*cfg.box_width) & (w["box_maxc"] <= ma200 * 1.03) & (c < ma200)
                  & (pos <= cfg.box_buy_pos) & (w["box_start"] >= ev.start) & alive)
    out["box_stop"] = np.minimum(w["box_lo"] * 0.95, c * (1 - cfg.min_stop_gap / 2))
    out["box_target"] = w["box_hi"]

    # 200일선 회복 초입
    strong = (c > ma200 * (1 + cfg.reclaim_strength)) & (w["below200_recent"] == 1)
    recent_strong = strong.astype(float).rolling(cfg.reclaim_days, min_periods=1).max() == 1
    above = (c > ma200) & (c <= ma200 * (1 + cfg.reclaim_max_above))   # 200일선 바로 위(초입)
    dry_bear = (c < o) & (v <= w["vol20"] * cfg.dry_volume_ratio) & above
    engulf = (c > o) & dry_bear.shift(1, fill_value=False) & (c >= o.shift(1)) & above
    out["reclaim"] = (dry_bear | engulf) & recent_strong & alive
    out["reclaim_note"] = np.where(engulf, "음봉 먹는 양봉", np.where(dry_bear, "거래량 마른 음봉", ""))
    out["reclaim_stop"] = np.minimum(ma200 * 0.97, c * 0.95)
    out["reclaim_target"] = ev.peak

    # 50일선 눌림 (1차 상승 후)
    out["ma50"] = ((ma50 > ma200) & (c > ma200) & (c / ma50 - 1).abs().le(cfg.ma50_band)
                   & (c <= w["hi60c"] * (1 - cfg.ma50_min_pullback)) & ~broken & above_floor)
    out["ma50_stop"] = ma50 * 0.93
    out["ma50_target"] = w["hi60"]

    # 전고점 돌파 (수개월 횡보 후)
    level = w["hh250"]
    based = w["hh_recent"] < level                            # 최근 60일은 전고점 아래에서 횡보
    first = c > level
    out["breakout"] = (first & based & (v >= w["vol50"] * cfg.breakout_volume)
                       & (c > ma200) & ~broken & above_floor)
    out["breakout_stop"] = level * (1 - cfg.breakout_stop)
    out["breakout_target"] = np.nan
    out["breakout_level"] = level
    return out


def active_now(sig: pd.DataFrame, ind: pd.DataFrame) -> List[dict]:
    """기준일(마지막 행) 현재 유효한 타점들."""
    if sig.empty:
        return []
    today = sig.index[-1]
    close = float(ind.loc[today, "close"])
    ma200 = float(ind.loc[today, "ma200"])
    res = []
    for key, meta in SETUPS.items():
        col = sig[key].fillna(False).astype(bool)
        n = VALID_DAYS.get(key, 1)
        hits = col.iloc[-n:]
        if not hits.any():
            continue
        day = hits[hits].index[-1]
        stop = float(sig.loc[day, f"{key}_stop"])
        target = sig.loc[day, f"{key}_target"]
        target = None if pd.isna(target) else float(target)
        if key == "reclaim" and close <= ma200:
            continue
        if key == "breakout" and close <= float(sig.loc[day, "breakout_level"]):
            continue
        if close <= stop:
            continue
        rr = (target - close) / (close - stop) if target and target > close else None
        note = sig.loc[day, "reclaim_note"] if key == "reclaim" else ""
        res.append({"key": key, "name": meta["name"], "short": meta["short"], "risk": meta["risk"],
                    "date": day.strftime("%Y-%m-%d"), "entry": close, "stop": stop,
                    "target": target, "rr": rr, "note": note})
    return res


# --------------------------------------------------------------------------
# 과거 검증
# --------------------------------------------------------------------------
def simulate(ind: pd.DataFrame, key: str, entry_date: pd.Timestamp, entry: float,
             stop: float, target: Optional[float], cfg: Config) -> dict:
    """
    진입일 종가 매수 후
      * 주봉 종가 < 손절가 -> 그 주 종가 청산
      * 고가 >= 목표가     -> 목표가 청산
      * 목표 없는 돌파 타점 -> 주봉 종가가 200일선 아래면 청산
      * horizon_months 경과 -> 종가 청산
    """
    horizon_end = entry_date + pd.DateOffset(months=cfg.horizon_months)
    seg = ind.loc[entry_date:horizon_end].iloc[1:]
    base = {"entry_date": entry_date, "entry": entry, "stop": stop, "target": target}
    if seg.empty:
        return {**base, "exit_date": None, "exit": np.nan, "outcome": "보유중", "ret": np.nan,
                "max_gain": np.nan, "hold_days": 0}
    wk = seg["wclose"]
    stop_hit = seg.index[wk < stop]
    t_stop = stop_hit[0] if len(stop_hit) else None
    t_tgt = None
    if target is not None:
        tg = seg.index[seg["high"] >= target]
        t_tgt = tg[0] if len(tg) else None
    t_trend = None
    if target is None:
        tr = seg.index[wk < seg["ma200"]]
        t_trend = tr[0] if len(tr) else None

    cands = [(t, k) for t, k in ((t_tgt, "목표도달"), (t_stop, "손절"), (t_trend, "추세이탈")) if t is not None]
    if cands:
        xd, out = min(cands, key=lambda x: (x[0], x[1] != "목표도달"))
        xp = max(target, float(seg.loc[xd, "open"])) if out == "목표도달" else float(seg.loc[xd, "close"])
    elif horizon_end <= ind.index[-1]:
        xd, xp, out = seg.index[-1], float(seg["close"].iloc[-1]), "기간만료"
    else:
        xd, xp, out = seg.index[-1], float(seg["close"].iloc[-1]), "보유중"
    upto = seg.loc[:xd]
    if upto["jump"].any():
        return {**base, "exit_date": xd, "exit": np.nan, "outcome": "데이터이상", "ret": np.nan,
                "max_gain": np.nan, "hold_days": (xd - entry_date).days}
    return {**base, "exit_date": xd, "exit": xp, "outcome": out, "ret": xp / entry - 1,
            "max_gain": upto["high"].max() / entry - 1, "hold_days": (xd - entry_date).days}


def backtest_event(ind: pd.DataFrame, ev: Event, cfg: Config) -> List[dict]:
    """이벤트마다 타점별 '첫 발생일'에 진입했다면의 결과."""
    sig = signals(ind, ev, cfg)
    trades = []
    for key, meta in SETUPS.items():
        if sig.empty or key not in sig or not sig[key].fillna(False).any():
            continue
        day = sig.index[sig[key].fillna(False).astype(bool)][0]
        target = sig.loc[day, f"{key}_target"]
        t = simulate(ind, key, day, float(ind.loc[day, "close"]), float(sig.loc[day, f"{key}_stop"]),
                     None if pd.isna(target) else float(target), cfg)
        t.update(key=key, setup=meta["name"], risk=meta["risk"])
        trades.append(t)
    return trades


def trigger_marks(sig: pd.DataFrame, ind: pd.DataFrame, limit_per_key: int = 6) -> List[dict]:
    """차트 표시용: 타점이 새로 켜진 날(연속 구간의 첫날)."""
    marks = []
    for key, meta in SETUPS.items():
        if sig.empty or key not in sig:
            continue
        col = sig[key].fillna(False).astype(bool)
        starts = col & ~col.shift(1, fill_value=False)
        for day in col.index[starts][:limit_per_key]:
            marks.append({"date": day.strftime("%Y-%m-%d"), "price": float(ind.loc[day, "low"]),
                          "key": key, "label": meta["short"], "color": meta["color"]})
    return marks
