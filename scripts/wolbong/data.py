"""
데이터 모듈
-----------
pykrx 로 일봉(OHLCV)을 받아 로컬 캐시(cache/daily/*.csv)에 저장하고,
월봉은 일봉을 리샘플링해서 만든다.

* 일봉/월봉을 모두 같은 원천에서 만들기 때문에
  '월봉 신호 -> 일봉 청산' 로직 사이에 데이터 불일치가 생기지 않는다.
* pykrx 의 지수 API 와 달리 OHLCV 조회는 KRX 인증 없이 동작한다.
"""

from __future__ import annotations

import atexit
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

# life-bot: 캐시 위치는 WOLBONG_CACHE(기본 .wolbong-cache). 워크플로가 actions/cache 로 이어 쓴다.
_CACHE_ROOT = os.environ.get("WOLBONG_CACHE", ".wolbong-cache")
CACHE_DIR = os.path.join(_CACHE_ROOT, "daily")
META_PATH = os.path.join(_CACHE_ROOT, "fetch_meta.json")

# 오프라인 모드: 네트워크 조회를 하지 않고 캐시만 사용한다(--offline).
OFFLINE = False
_COLMAP = {"시가": "open", "고가": "high", "저가": "low",
           "종가": "close", "거래량": "volume", "거래대금": "value"}


def _sanitize(df: "pd.DataFrame") -> "pd.DataFrame":
    """
    거래정지/무거래일 정리.
    * 종가 0원 행은 제거
    * 시가/고가/저가가 0 이거나 결측이면 종가로 대체(체결가 계산 오류 방지)
    """
    if df.empty:
        return df
    df = df[df["close"] > 0].copy()
    for col in ("open", "high", "low"):
        if col in df.columns:
            df.loc[df[col] <= 0, col] = np.nan
            df[col] = df[col].fillna(df["close"])
    return df


# --------------------------------------------------------------------------
# 원천 조회
# --------------------------------------------------------------------------
def _fetch(ticker: str, start: str, end: str, retries: int = 3,
           pause: float = 0.2) -> "pd.DataFrame":
    """pykrx 일봉 조회 (수정주가 기준). 오프라인 모드면 조회하지 않는다."""
    if OFFLINE:
        return pd.DataFrame()

    from pykrx import stock

    f, t = start.replace("-", ""), end.replace("-", "")
    last_exc: Optional[Exception] = None

    for attempt in range(retries):
        try:
            df = stock.get_market_ohlcv(f, t, ticker, adjusted=True)
            if df is None or df.empty:
                return pd.DataFrame()
            df = df.rename(columns=_COLMAP)
            keep = [c for c in ["open", "high", "low", "close", "volume"] if c in df.columns]
            df = df[keep].astype(float)
            df.index = pd.to_datetime(df.index)
            df.index.name = "date"
            df = _sanitize(df)
            time.sleep(pause)
            return df
        except Exception as exc:                            # noqa: BLE001
            last_exc = exc
            time.sleep(pause * (attempt + 2))

    print(f"  [warn] {ticker} 조회 실패: {type(last_exc).__name__} {last_exc}")
    return pd.DataFrame()


# --------------------------------------------------------------------------
# 조회 이력 (fetch_meta.json)
# --------------------------------------------------------------------------
# pykrx 무료 백엔드는 최근 약 3,000거래일까지만 준다. 그래서 그보다 이전 구간은
# 매번 조회해도 늘 빈 응답이 온다. 종목별로 '어느 시점까지 조회를 시도했는지'를
# 기록해 두고 같은 구간을 다시 조회하지 않는다(실행 시간이 크게 줄어든다).
_meta_lock = threading.Lock()
_meta: Optional[Dict[str, str]] = None
_meta_dirty = False


def _meta_load() -> Dict[str, str]:
    global _meta
    if _meta is None:
        try:
            with open(META_PATH, encoding="utf-8") as fh:
                _meta = json.load(fh)
        except Exception:                                   # noqa: BLE001
            _meta = {}
    return _meta


def _meta_save() -> None:
    global _meta_dirty
    with _meta_lock:
        if not _meta_dirty or _meta is None:
            return
        os.makedirs(os.path.dirname(META_PATH) or ".", exist_ok=True)
        tmp = f"{META_PATH}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_meta, fh)
        os.replace(tmp, META_PATH)
        _meta_dirty = False


atexit.register(_meta_save)


def _older_already_tried(ticker: str, start_ts: "pd.Timestamp") -> bool:
    with _meta_lock:
        rec = _meta_load().get(ticker)
    return rec is not None and pd.Timestamp(rec) <= start_ts


def _mark_older_tried(ticker: str, start_ts: "pd.Timestamp") -> None:
    global _meta_dirty
    with _meta_lock:
        meta = _meta_load()
        cur = meta.get(ticker)
        if cur is None or pd.Timestamp(cur) > start_ts:
            meta[ticker] = start_ts.strftime("%Y-%m-%d")
            _meta_dirty = True


# --------------------------------------------------------------------------
# 캐시 계층
# --------------------------------------------------------------------------
def _cache_path(ticker: str) -> str:
    return os.path.join(CACHE_DIR, f"{ticker}.csv")


def _read_cache(ticker: str) -> "pd.DataFrame":
    """캐시 읽기. 비어 있거나 손상된 파일은 없는 것으로 취급한다."""
    path = _cache_path(ticker)
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return pd.DataFrame()
    try:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
    except Exception:                                       # noqa: BLE001
        return pd.DataFrame()
    if df.empty or "close" not in df.columns:
        return pd.DataFrame()
    df.index.name = "date"
    return _sanitize(df)


def _write_cache(ticker: str, df: "pd.DataFrame") -> None:
    """원자적 쓰기(임시파일 -> rename). 여러 프로세스가 동시에 돌아도 안전."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = _cache_path(ticker)
    tmp = f"{path}.{os.getpid()}.tmp"
    df.sort_index().to_csv(tmp)
    os.replace(tmp, path)


def load_daily(ticker: str, start: str, end: str,
               refresh: bool = False) -> "pd.DataFrame":
    """
    일봉을 캐시 우선으로 로드한다.
    캐시가 요청 구간을 덮지 못하면 부족한 앞/뒤 구간만 추가로 받아 병합한다.
    """
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    cached = pd.DataFrame() if refresh else _read_cache(ticker)

    if cached.empty:
        merged = _fetch(ticker, start, end)
    else:
        parts = [cached]
        # 과거 구간 보강 (한 번 시도해서 데이터가 없던 구간은 다시 조회하지 않는다)
        if cached.index.min() > start_ts + pd.Timedelta(days=7) \
                and not _older_already_tried(ticker, start_ts):
            older = _fetch(ticker, start,
                           (cached.index.min() - pd.Timedelta(days=1)).strftime("%Y-%m-%d"))
            if not older.empty:
                parts.append(older)
            if not OFFLINE:
                _mark_older_tried(ticker, start_ts)
        # 최신 구간 보강 — life-bot 은 장중(14:30)에 돌아서 캐시의 마지막 봉이 '장중 미완성 봉'일
        # 수 있다. 그래서 마지막 봉 다음 날부터가 아니라 최근 10일을 다시 받아 덮어쓴다
        # (keep="last"). 그러지 않으면 14:30 가격이 그 날 종가로 영영 남는다.
        if not OFFLINE and cached.index.max() < end_ts:
            newer = _fetch(ticker,
                           (cached.index.max() - pd.Timedelta(days=10)).strftime("%Y-%m-%d"), end)
            if not newer.empty:
                parts.append(newer)
        merged = pd.concat(parts)
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()

    if merged.empty:
        return merged

    _write_cache(ticker, merged)
    return merged.loc[(merged.index >= start_ts) & (merged.index <= end_ts)].copy()


def load_many(tickers: Iterable[str], start: str, end: str,
              refresh: bool = False, workers: int = 1,
              verbose: bool = True) -> Dict[str, "pd.DataFrame"]:
    """여러 종목의 일봉을 한 번에 로드한다(workers>1 이면 병렬)."""
    tickers = list(tickers)
    out: Dict[str, pd.DataFrame] = {}

    def _one(tk: str):
        return tk, load_daily(tk, start, end, refresh=refresh)

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i, (tk, df) in enumerate(pool.map(_one, tickers), 1):
                if not df.empty:
                    out[tk] = df
                if verbose and i % 25 == 0:
                    print(f"  [data] {i}/{len(tickers)} 로드")
    else:
        for i, tk in enumerate(tickers, 1):
            _, df = _one(tk)
            if not df.empty:
                out[tk] = df
            if verbose and i % 25 == 0:
                print(f"  [data] {i}/{len(tickers)} 로드")

    _meta_save()
    if verbose:
        print(f"  [data] 완료: {len(out)}/{len(tickers)}종목")
    return out


# --------------------------------------------------------------------------
# 월봉 변환
# --------------------------------------------------------------------------
def to_monthly(daily: "pd.DataFrame", drop_partial: bool = True,
               as_of: Optional[str] = None) -> "pd.DataFrame":
    """
    일봉 -> 월봉 리샘플링.

    drop_partial=True 이면 아직 끝나지 않은 '진행 중인 달'은 버린다.
    (사양서는 '매월 말일 종가 기준' 스크리닝이므로 기본값 True)
    """
    if daily.empty:
        return daily

    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    m = daily.resample("ME").agg({k: v for k, v in agg.items() if k in daily.columns})
    m = m.dropna(subset=["close"])
    tmp = daily[["close"]].copy()
    tmp["_d"] = tmp.index
    m["last_trading_day"] = tmp.resample("ME")["_d"].max()

    if drop_partial and len(m):
        ref = pd.Timestamp(as_of) if as_of else daily.index.max()
        # 마지막 월봉의 '달'이 기준일의 달과 같으면 미완성 봉으로 간주
        if m.index[-1].year == ref.year and m.index[-1].month == ref.month:
            if ref < m.index[-1]:          # 월말(ME) 이전 = 진행 중
                m = m.iloc[:-1]
    return m


def monthly_map(daily_map: Dict[str, "pd.DataFrame"], drop_partial: bool = True,
                as_of: Optional[str] = None) -> Dict[str, "pd.DataFrame"]:
    """일봉 dict -> 월봉 dict."""
    return {tk: to_monthly(df, drop_partial=drop_partial, as_of=as_of)
            for tk, df in daily_map.items() if not df.empty}
