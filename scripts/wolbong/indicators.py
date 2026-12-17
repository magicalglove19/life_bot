"""
지표 계산 모듈
--------------
이동평균 + 캔들 형태(몸통/꼬리/거래량) 지표를 벡터 연산으로 계산한다.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(series: "pd.Series", period: int, min_periods: int | None = None) -> "pd.Series":
    """단순 이동평균."""
    return series.rolling(period, min_periods=min_periods or period).mean()


def candle_features(df: "pd.DataFrame") -> "pd.DataFrame":
    """
    캔들 한 개의 형태를 수치화한다.

    upper_wick_ratio : (고가 - 몸통상단) / (고가 - 저가)  -> 윗꼬리 비중
    lower_wick_ratio : (몸통하단 - 저가) / (고가 - 저가)
    body_ratio       : (종가 - 시가) / 시가              -> 음수면 음봉
    is_bearish       : 종가 < 시가
    """
    out = pd.DataFrame(index=df.index)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    body_top = df[["open", "close"]].max(axis=1)
    body_bot = df[["open", "close"]].min(axis=1)

    out["upper_wick_ratio"] = ((df["high"] - body_top) / rng).fillna(0.0)
    out["lower_wick_ratio"] = ((body_bot - df["low"]) / rng).fillna(0.0)
    out["body_ratio"] = (df["close"] - df["open"]) / df["open"]
    out["is_bearish"] = df["close"] < df["open"]
    out["ret"] = df["close"].pct_change()
    if "volume" in df.columns:
        out["vol_ma20"] = df["volume"].rolling(20, min_periods=5).mean()
        out["vol_multiple"] = df["volume"] / out["vol_ma20"]
    return out
