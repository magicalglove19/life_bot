"""
스크리너 모듈 - 사양서 2.2 / 2.3
--------------------------------
월봉 데이터에 대해 조건 A~E 와 디테일 필터를 '벡터 연산'으로 한 번에 계산한다.
=> 과거 모든 월에 대한 신호 시계열이 만들어지므로 백테스터가 그대로 재사용한다.

조건 (사양서 2.2)
  A: Close[0] >  5MA[0]      (당월  - 5개월선 위)
  B: Close[1] >  5MA[1]      (1달전 - 5개월선 위)
  C: Close[2] >  5MA[2]      (2달전 - 5개월선 위)
  D: Close[3] <= 5MA[3]      (3달전 - 5개월선 아래  => '최초 돌파' 확정)
  E: Close[0] <  60MA[0]     (중장기 역배열 바닥권)

디테일 필터 (사양서 2.3)
  F1(조용한 돌파): 최근 3개월 월봉 수익률 평균 <= max_avg_3m_return
                   그리고 3개월 중 최대 월수익률 <= max_single_month_return
  F2(캔들 품질) : 당월 캔들이 '긴 윗꼬리 음봉' 또는 '강한 장대음봉' 이면 제외
"""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import ScreenConfig
from .indicators import candle_features, sma


def compute_signals(monthly: "pd.DataFrame", cfg: ScreenConfig) -> "pd.DataFrame":
    """
    월봉 DataFrame -> 조건별 불리언 + 최종 signal 시계열.

    Returns
    -------
    DataFrame(index=월말, columns=[close, ma_short, ma_long, cond_a..cond_e,
              f_quiet, f_candle, core_signal, signal, avg_3m_ret, max_3m_ret,
              upper_wick_ratio, body_ratio, gap_to_long_ma])
    """
    if monthly is None or len(monthly) < cfg.min_monthly_bars:
        return pd.DataFrame()

    c = monthly["close"]
    res = pd.DataFrame(index=monthly.index)
    res["close"] = c
    res["ma_short"] = sma(c, cfg.ma_short)
    res["ma_long"] = sma(c, cfg.ma_long, min_periods=cfg.ma_long_min_periods)

    above = c > res["ma_short"]                 # 각 월의 '5개월선 위' 여부

    # --- 조건 A~C: 최근 N개월 연속 안착 ---
    cond_above = above.copy()
    for k in range(1, cfg.above_months):
        cond_above &= above.shift(k, fill_value=False)
    res["cond_a"] = above
    res["cond_b"] = above.shift(1, fill_value=False)
    res["cond_c"] = above.shift(2, fill_value=False)

    # --- 조건 D: N+1봉 전에는 5개월선 아래 (최초 돌파) ---
    below_before = (c <= res["ma_short"]).shift(cfg.above_months, fill_value=False)
    res["cond_d"] = below_before

    # --- 조건 E: 60개월선 아래 (역배열 바닥권) ---
    if cfg.require_below_long_ma:
        cond_e = (c < res["ma_long"]) & res["ma_long"].notna()
    else:
        cond_e = pd.Series(True, index=c.index)
    res["cond_e"] = cond_e
    res["gap_to_long_ma"] = c / res["ma_long"] - 1.0

    res["core_signal"] = cond_above & below_before & cond_e

    # --- 디테일 필터 F1: 조용한 돌파 ---
    ret = c.pct_change()
    res["avg_3m_ret"] = ret.rolling(cfg.above_months).mean()
    res["max_3m_ret"] = ret.rolling(cfg.above_months).max()
    if cfg.use_quiet_breakout_filter:
        f_quiet = (res["avg_3m_ret"] <= cfg.max_avg_3m_return) & \
                  (res["max_3m_ret"] <= cfg.max_single_month_return)
    else:
        f_quiet = pd.Series(True, index=c.index)
    res["f_quiet"] = f_quiet.astype(bool)

    # --- 디테일 필터 F2: 음봉 / 긴 윗꼬리 배제 ---
    feats = candle_features(monthly)
    res["upper_wick_ratio"] = feats["upper_wick_ratio"]
    res["body_ratio"] = feats["body_ratio"]
    if cfg.use_candle_filter:
        long_wick_bear = feats["is_bearish"] & (feats["upper_wick_ratio"] >= cfg.max_upper_wick_ratio)
        heavy_bear = feats["body_ratio"] <= -cfg.max_bearish_body
        f_candle = ~(long_wick_bear | heavy_bear)
    else:
        f_candle = pd.Series(True, index=c.index)
    res["f_candle"] = f_candle

    # --- 유동성 ---
    if cfg.min_avg_month_volume > 0 and "volume" in monthly.columns:
        f_liq = monthly["volume"].rolling(3).mean() >= cfg.min_avg_month_volume
    else:
        f_liq = pd.Series(True, index=c.index)
    res["f_liquidity"] = f_liq.astype(bool)

    res["signal"] = res["core_signal"] & res["f_quiet"] & res["f_candle"] & res["f_liquidity"]
    return res


def build_signal_table(monthly_map: Dict[str, "pd.DataFrame"],
                       cfg: ScreenConfig,
                       verbose: bool = False) -> Dict[str, "pd.DataFrame"]:
    """종목별 신호 시계열을 한꺼번에 만든다."""
    out: Dict[str, pd.DataFrame] = {}
    for tk, m in monthly_map.items():
        sig = compute_signals(m, cfg)
        if not sig.empty:
            out[tk] = sig
    if verbose:
        print(f"  [screen] 신호 계산 완료: {len(out)}종목")
    return out


def screen_at(signal_map: Dict[str, "pd.DataFrame"],
              as_of: Optional[str] = None,
              names: Optional[Dict[str, str]] = None,
              markets: Optional[Dict[str, str]] = None,
              rank_by: str = "quiet") -> "pd.DataFrame":
    """
    특정 월말 시점에 조건을 만족한 종목 목록을 뽑는다.

    기준월은 하나로 고정된다.
      * as_of 지정  -> 그 날짜가 속한 달
      * as_of 생략  -> 전체 종목 중 가장 최근 완성 월봉의 달

    거래정지/상장폐지 등으로 데이터가 기준월보다 오래된 종목은 제외한다.
    (그러지 않으면 2021년에 멈춘 종목의 옛날 신호가 목록에 섞여 나온다)

    결과 DataFrame 의 attrs 에 기준월(ref_month)과 제외 종목 수(stale_count)를 담는다.
    """
    if not signal_map:
        return pd.DataFrame()

    # --- 기준월 결정 -------------------------------------------------
    if as_of:
        ref = pd.Timestamp(as_of)
    else:
        ref = max(sig.index[-1] for sig in signal_map.values() if len(sig))
    ref_ym = (ref.year, ref.month)

    rows: List[dict] = []
    stale = 0

    for tk, sig in signal_map.items():
        if sig.empty:
            continue
        valid = sig.index[sig.index <= ref]
        if len(valid) == 0:
            continue
        idx = valid[-1]
        # 기준월의 월봉이 없는 종목(데이터 정지/공백)은 제외
        if (idx.year, idx.month) != ref_ym:
            stale += 1
            continue

        row = sig.loc[idx]
        if not bool(row["signal"]):
            continue
        rows.append({
            "ticker": tk,
            "name": (names or {}).get(tk, ""),
            "market": (markets or {}).get(tk, ""),
            "signal_month": idx.strftime("%Y-%m"),
            "close": round(float(row["close"]), 1),
            "ma5": round(float(row["ma_short"]), 1),
            "ma60": round(float(row["ma_long"]), 1) if pd.notna(row["ma_long"]) else np.nan,
            "gap_to_ma60": round(float(row["gap_to_long_ma"]), 3)
                            if pd.notna(row["gap_to_long_ma"]) else np.nan,
            "avg_3m_ret": round(float(row["avg_3m_ret"]), 3),
            "max_3m_ret": round(float(row["max_3m_ret"]), 3),
            "upper_wick": round(float(row["upper_wick_ratio"]), 2),
            "body_ratio": round(float(row["body_ratio"]), 3),
        })

    df = pd.DataFrame(rows)
    if not df.empty:
        if rank_by == "quiet":            # 조용하게 안착한 종목 우선 (사양서 2.3)
            df = df.sort_values("avg_3m_ret", ascending=True)
        elif rank_by == "momentum":
            df = df.sort_values("avg_3m_ret", ascending=False)
        elif rank_by == "random":
            df = df.sample(frac=1.0, random_state=42)
        df = df.reset_index(drop=True)

    df.attrs["ref_month"] = f"{ref.year}-{ref.month:02d}"
    df.attrs["stale_count"] = stale
    return df


def explain(signal_map: Dict[str, "pd.DataFrame"], ticker: str,
            months: int = 6) -> "pd.DataFrame":
    """특정 종목이 왜 통과/탈락했는지 조건별로 확인(디버깅용)."""
    sig = signal_map.get(ticker)
    if sig is None or sig.empty:
        return pd.DataFrame()
    cols = ["close", "ma_short", "ma_long", "cond_a", "cond_b", "cond_c",
            "cond_d", "cond_e", "f_quiet", "f_candle", "signal"]
    return sig[cols].tail(months)
