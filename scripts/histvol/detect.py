"""
역사적 거래량 판별 엔진
----------------------
1) resample      : 일봉 -> 주봉/월봉
2) find_spikes   : 봉 단위로 조건(거래량 기록 + 바닥권 위치) 판정
3) cluster       : 인접한 스파이크 봉들을 하나의 '이벤트'로 묶음
4) find_events   : 주봉·월봉 이벤트를 합쳐 종목별 이벤트 목록 생성
5) evaluate      : 기준일 현재 상태(눌림 구간/상승 진행/대기/무효)와 손익비 계산
6) forward_stats : 이벤트 이후 실제로 어땠는지(사례 검증용)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import Config

PPY = {"W": 52, "M": 12}                   # 1년당 봉 수
RULE = {"W": "W-FRI", "M": "ME"}
LOW_WINDOW = {"W": 4, "M": 1}              # 스파이크 직전 저점을 찾을 봉 수
TF_KO = {"W": "주봉", "M": "월봉"}


def resample(daily: pd.DataFrame, tf: str) -> pd.DataFrame:
    bars = daily.resample(RULE[tf]).agg({"open": "first", "high": "max", "low": "min",
                                         "close": "last", "volume": "sum"})
    bars = bars.dropna(subset=["close"])
    # 봉 라벨은 실제 마지막 거래일로 (주말/월말 휴장일 라벨 방지)
    last_day = daily["close"].resample(RULE[tf]).apply(lambda s: s.index.max())
    bars.index = pd.DatetimeIndex(last_day.loc[bars.index].values)
    return bars


def week_end_close(daily: pd.DataFrame) -> pd.Series:
    """일봉 인덱스에 맞춘 '주봉 종가' (그 주 마지막 거래일에만 값, 나머지는 NaN)."""
    wk = daily.index.to_period("W-FRI")
    is_last = pd.Series(wk, index=daily.index).shift(-1) != pd.Series(wk, index=daily.index)
    return daily["close"].where(is_last)


def add_ma(daily: pd.DataFrame, periods=(150, 200)) -> pd.DataFrame:
    daily = daily.copy()
    for p in periods:
        daily[f"ma{p}"] = daily["close"].rolling(p, min_periods=p).mean()
    return daily


# --------------------------------------------------------------------------
# 봉 단위 판정
# --------------------------------------------------------------------------
def find_spikes(bars: pd.DataFrame, cfg: Config, tf: str) -> pd.DataFrame:
    n = len(bars)
    ppy = PPY[tf]
    if n < ppy * cfg.min_history_years:
        return bars.iloc[0:0].assign(qualified=pd.Series(dtype=bool))

    dates = bars.index
    vol = bars["volume"].to_numpy(float)
    high = bars["high"].to_numpy(float)
    low = bars["low"].to_numpy(float)
    close = bars["close"].to_numpy(float)

    # ① 'N년 만의 최대 거래량' : 과거 최대의 near_max 이상인 가장 긴 기간
    record_years = np.zeros(n)
    since_start = np.zeros(n, dtype=bool)
    for i in range(1, n):
        if vol[i] <= 0:
            continue
        bigger = np.flatnonzero(vol[:i] > vol[i] / cfg.near_max)
        if bigger.size:
            record_years[i] = (dates[i] - dates[bigger[-1]]).days / 365.25
        else:
            record_years[i] = (dates[i] - dates[0]).days / 365.25
            since_start[i] = True

    s_vol = pd.Series(vol, index=dates)
    med = s_vol.shift(1).rolling(ppy, min_periods=ppy // 2).median().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        multiple = np.where(med > 0, vol / med, np.nan)

    # ② 바닥권 위치
    lb = int(round(ppy * cfg.peak_lookback_years))
    peak = pd.Series(high, index=dates).shift(1).rolling(lb, min_periods=ppy).max().to_numpy()
    range_low = pd.Series(low, index=dates).rolling(lb, min_periods=ppy).min().to_numpy()
    pre_low = pd.Series(low, index=dates).rolling(LOW_WINDOW[tf] + 1, min_periods=1).min().to_numpy()
    low_1y = pd.Series(low, index=dates).rolling(ppy, min_periods=ppy // 2).min().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = 1 - pre_low / peak                      # 고점 대비 하락폭
        range_pos = (pre_low - range_low) / (peak - range_low)
        rise_from_low = pre_low / low_1y - 1               # 1년 저점에서 이미 얼마나 올라왔나
        close_vs_peak = close / peak

    hist_years = np.array([(d - dates[0]).days / 365.25 for d in dates])

    out = bars.copy()
    out["record_years"] = record_years
    out["since_start"] = since_start
    out["vol_multiple"] = multiple
    out["peak"] = peak
    out["drawdown"] = drawdown
    out["range_pos"] = range_pos
    out["rise_from_low"] = rise_from_low
    out["close_vs_peak"] = close_vs_peak
    out["c_volume"] = (record_years >= cfg.min_record_years) & (np.nan_to_num(multiple) >= cfg.min_vol_multiple) \
        & (hist_years >= cfg.min_history_years)
    out["c_bottom"] = (np.nan_to_num(drawdown) >= cfg.min_drawdown) \
        & (np.nan_to_num(rise_from_low, nan=9) <= cfg.max_rise_from_low) \
        & (np.nan_to_num(close_vs_peak, nan=1) <= cfg.max_close_vs_peak)
    out["qualified"] = out["c_volume"] & out["c_bottom"]
    return out


# --------------------------------------------------------------------------
# 이벤트
# --------------------------------------------------------------------------
@dataclass
class Event:
    anchor: pd.Timestamp          # 거래량이 가장 컸던 봉
    start: pd.Timestamp
    end: pd.Timestamp             # 이벤트 마지막 봉(이후 구간이 '눌림' 판단 구간)
    timeframes: List[str]
    volume: float
    record_years: float
    since_start: bool
    vol_multiple: float
    drawdown: float
    peak: float                   # 직전 고점(목표가 기준)
    spike_low: float              # 이벤트 구간 저점(손절 기준)
    spike_high: float
    anchor_close: float

    def label(self) -> str:
        tf = "+".join(TF_KO[t] for t in self.timeframes)
        yrs = f"{self.record_years:.1f}년+" if self.since_start else f"{self.record_years:.1f}년"
        return f"{tf} {yrs} 만의 최대"


def _cluster(sp: pd.DataFrame, tf: str, cfg: Config) -> List[Event]:
    q = np.flatnonzero(sp["qualified"].to_numpy())
    if q.size == 0:
        return []
    gap = cfg.cluster_gap_bars[tf]
    groups, cur = [], [q[0]]
    for k in q[1:]:
        if k - cur[-1] <= gap:
            cur.append(k)
        else:
            groups.append(cur)
            cur = [k]
    groups.append(cur)

    events = []
    for g in groups:
        seg = sp.iloc[g[0]:g[-1] + 1]
        a = sp.iloc[g][["volume"]].idxmax().iloc[0]
        row = sp.loc[a]
        events.append(Event(
            anchor=a, start=seg.index[0], end=seg.index[-1], timeframes=[tf],
            volume=float(row["volume"]), record_years=float(sp.iloc[g]["record_years"].max()),
            since_start=bool(row["since_start"]), vol_multiple=float(row["vol_multiple"]),
            drawdown=float(row["drawdown"]), peak=float(row["peak"]),
            spike_low=float(seg["low"].min()), spike_high=float(seg["high"].max()),
            anchor_close=float(row["close"]),
        ))
    return events


def find_events(daily: pd.DataFrame, cfg: Config) -> List[Event]:
    by_tf: Dict[str, List[Event]] = {}
    for tf in cfg.timeframes:
        by_tf[tf] = _cluster(find_spikes(resample(daily, tf), cfg, tf), tf, cfg)

    events = list(by_tf.get("W", []))
    for m in by_tf.get("M", []):
        m_start = m.start - pd.offsets.MonthBegin(2)       # 월봉 구간 ±1개월과 겹치는 주봉 이벤트
        m_end = m.end + pd.offsets.MonthEnd(1)
        hit = [e for e in events if e.end >= m_start and e.start <= m_end]
        if hit:
            for e in hit:
                if "M" not in e.timeframes:
                    e.timeframes.append("M")
                e.record_years = max(e.record_years, m.record_years)
        else:
            # 월봉에만 잡힌 경우: 그 월 구간의 일봉으로 저점/고점 계산
            seg = daily.loc[m.start - pd.offsets.MonthBegin(1):m.end]
            if not seg.empty:
                m.spike_low, m.spike_high = float(seg["low"].min()), float(seg["high"].max())
            events.append(m)
    return sorted(events, key=lambda e: e.anchor)


# --------------------------------------------------------------------------
# 현재 상태 평가
# --------------------------------------------------------------------------
STAGES = {
    "PULLBACK": "① 이평선 눌림 (매수 검토)",
    "BELOW": "② 이평선 아래 매집 대기",
    "RUNNING": "③ 이평선 위 상승 진행",
    "DONE": "✓ 직전 고점 도달 (신호 소진)",
    "INVALID": "✕ 스파이크 저점 이탈 (무효)",
}
STAGE_ORDER = {k: i for i, k in enumerate(STAGES)}


@dataclass
class Status:
    code: str
    as_of: pd.Timestamp
    close: float
    stage: str
    event: Event
    ma150: float
    ma200: float
    dist150: float
    dist200: float
    ma200_rising: Optional[bool]
    months_since: float
    stop: float
    target: float
    risk_pct: float
    reward_pct: float
    rr: float
    broke_low_before: bool
    setups: List[dict] = field(default_factory=list)   # 기준일 현재 유효한 매수 타점(setups.active_now)


def evaluate(code: str, daily: pd.DataFrame, events: List[Event], cfg: Config,
             as_of: Optional[pd.Timestamp] = None) -> Optional[Status]:
    p150, p200 = cfg.ma_periods
    d = add_ma(daily, cfg.ma_periods)
    if as_of is not None:
        d = d.loc[:as_of]
    if len(d) < p200:
        return None
    today = d.index[-1]
    live = [e for e in events if e.end <= today
            and e.end >= today - pd.DateOffset(months=cfg.recent_months)]
    if not live:
        return None
    ev = live[-1]
    last = d.iloc[-1]
    close, m150, m200 = float(last["close"]), float(last[f"ma{p150}"]), float(last[f"ma{p200}"])
    d150, d200 = close / m150 - 1, close / m200 - 1
    prev200 = d[f"ma{p200}"].iloc[-21] if len(d) > p200 + 20 else np.nan
    rising = None if np.isnan(prev200) else bool(m200 > prev200)

    after = d.loc[ev.end:]
    floor = ev.spike_low * (1 - cfg.invalid_below_low)
    wclose = week_end_close(d).loc[ev.end:]
    wclose.iloc[-1] = close                                # 진행 중인 주는 현재가로 판단
    broke_before = bool((wclose < floor).any())
    reached_peak = bool((after["high"] >= ev.peak).any())

    def in_zone(x: float) -> bool:
        return cfg.zone_below <= x <= cfg.zone_above

    if wclose.iloc[-1] < floor:
        stage = "INVALID"
    elif reached_peak:
        stage = "DONE"
    elif in_zone(d150) or in_zone(d200):
        stage = "PULLBACK"
    elif close > max(m150, m200):
        stage = "RUNNING"
    else:
        stage = "BELOW"

    stop, target = floor, ev.peak                         # 손절 = 스파이크 저점 -5% (무효 기준)
    risk = close / stop - 1 if stop > 0 else np.nan
    reward = target / close - 1
    rr = (target - close) / (close - stop) if close > stop and target > close else np.nan

    return Status(code=code, as_of=today, close=close, stage=stage, event=ev,
                  ma150=m150, ma200=m200, dist150=d150, dist200=d200, ma200_rising=rising,
                  months_since=(today - ev.end).days / 30.44, stop=stop, target=target,
                  risk_pct=risk, reward_pct=reward, rr=rr, broke_low_before=broke_before)


# --------------------------------------------------------------------------
# 사후 검증
# --------------------------------------------------------------------------
def forward_stats(daily: pd.DataFrame, ev: Event) -> dict:
    """스파이크 봉 종가 대비 N개월 후 수익률(ret_Nm) / 최대 상승률(max_Nm)."""
    base = ev.anchor_close
    res: dict = {}
    for m in (6, 12, 24):
        seg = daily.loc[ev.anchor:ev.anchor + pd.DateOffset(months=m)]
        full = ev.anchor + pd.DateOffset(months=m) <= daily.index[-1]
        res[f"max_{m}m"] = seg["high"].max() / base - 1 if len(seg) > 1 else np.nan
        res[f"ret_{m}m"] = seg["close"].iloc[-1] / base - 1 if full else np.nan
    return res


def event_dict(ev: Event) -> dict:
    x = asdict(ev)
    for k in ("anchor", "start", "end"):
        x[k] = x[k].strftime("%Y-%m-%d")
    x["label"] = ev.label()
    return x
