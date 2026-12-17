"""
시세 데이터
-----------
yfinance 로 2005년 이후 일봉을 받아 cache/daily/<코드>.csv 에 저장한다.
(FinanceDataReader/pykrx 무료 경로는 최근 약 3,000거래일만 줘서
 '10년 만의 거래량' 판단이나 2009년 하이닉스 같은 과거 사례 검증이 불가능하다.)

* 캐시가 있으면 마지막 날짜 이후만 추가로 받아 합친다.
* yfinance 조회가 실패한 종목은 FinanceDataReader(최근 12년)로 대체한다.
"""

from __future__ import annotations

import os
import warnings
from typing import Dict, Iterable, List, Tuple

import numpy as np
import pandas as pd

# HISTVOL_CACHE 로 캐시 위치를 바꿀 수 있다(기본 ./cache). GitHub Actions 에서 경로 고정용.
CACHE_ROOT = os.environ.get("HISTVOL_CACHE", "cache")
CACHE_DIR = os.path.join(CACHE_ROOT, "daily")
HISTORY_START = "2005-01-01"
COLS = ["open", "high", "low", "close", "volume"]

warnings.filterwarnings("ignore", category=FutureWarning)


def _path(code: str) -> str:
    return os.path.join(CACHE_DIR, f"{code}.csv")


def read_cache(code: str) -> pd.DataFrame:
    p = _path(code)
    if not os.path.exists(p) or os.path.getsize(p) == 0:
        return pd.DataFrame(columns=COLS)
    try:
        df = pd.read_csv(p, index_col=0, parse_dates=True)
        return df[COLS]
    except Exception:                                       # noqa: BLE001
        return pd.DataFrame(columns=COLS)


def _write_cache(code: str, df: pd.DataFrame) -> None:
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = f"{_path(code)}.{os.getpid()}.tmp"
    df.sort_index().to_csv(tmp)
    os.replace(tmp, _path(code))


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=COLS)
    df = df.rename(columns=str.lower)
    df = df[[c for c in COLS if c in df.columns]].astype(float)
    df = df[df["close"] > 0].copy()
    for c in ("open", "high", "low"):
        df.loc[df[c] <= 0, c] = np.nan
        df[c] = df[c].fillna(df["close"])
    df["volume"] = df["volume"].fillna(0)
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    df.index.name = "date"
    return df[~df.index.duplicated(keep="last")].sort_index()


def _yf_batch(symbols: List[str], start: str) -> Dict[str, pd.DataFrame]:
    import yfinance as yf

    raw = yf.download(symbols, start=start, auto_adjust=False, actions=False,
                      group_by="ticker", threads=True, progress=False)
    out: Dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    for s in symbols:
        try:
            part = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
            part = part.dropna(how="all")
            out[s] = _clean(part)
        except KeyError:
            out[s] = pd.DataFrame(columns=COLS)
    return out


def _fdr_one(code: str, start: str) -> pd.DataFrame:
    try:
        import FinanceDataReader as fdr

        return _clean(fdr.DataReader(code, start))
    except Exception:                                       # noqa: BLE001
        return pd.DataFrame(columns=COLS)


def last_business_day() -> pd.Timestamp:
    today = pd.Timestamp.today().normalize()
    return today - pd.offsets.BDay(0) if today.weekday() < 5 else today - pd.offsets.BDay(1)


def load_all(items: Iterable[Tuple[str, str]], offline: bool = False,
             refresh: bool = False, batch: int = 40,
             verbose: bool = True) -> Dict[str, pd.DataFrame]:
    """
    items : (코드, 야후심볼) 목록
    반환  : {코드: 일봉 DataFrame}
    """
    items = list(items)
    data: Dict[str, pd.DataFrame] = {}
    need_full: List[Tuple[str, str]] = []
    need_tail: List[Tuple[str, str]] = []
    target = last_business_day()
    today = pd.Timestamp.today().normalize()

    for code, sym in items:
        cached = pd.DataFrame(columns=COLS) if refresh else read_cache(code)
        data[code] = cached
        if offline:
            continue
        if cached.empty:
            need_full.append((code, sym))
        elif cached.index.max() < target or cached.index.max() >= today:
            # 당일 봉은 장중에 받았으면 미완성이라 매번 다시 받는다
            need_tail.append((code, sym))

    def run(group: List[Tuple[str, str]], start_of) -> None:
        for i in range(0, len(group), batch):
            chunk = group[i:i + batch]
            start = min(start_of(code) for code, _ in chunk)
            if verbose:
                print(f"  시세 수집 {i + len(chunk)}/{len(group)} (from {start})", flush=True)
            try:
                got = _yf_batch([s for _, s in chunk], start)
            except Exception as exc:                        # noqa: BLE001
                print(f"  [warn] yfinance 실패: {type(exc).__name__} {exc}")
                got = {}
            for code, sym in chunk:
                new = got.get(sym, pd.DataFrame(columns=COLS))
                old = data[code]
                if new.empty and old.empty:
                    new = _fdr_one(code, HISTORY_START)
                if new.empty:
                    continue
                merged = new if old.empty else pd.concat([old[old.index < new.index.min()], new])
                data[code] = merged
                _write_cache(code, merged)

    if need_full:
        if verbose:
            print(f"[data] 전체 이력 신규 수집: {len(need_full)}종목 (최초 1회, 1~3분)")
        run(need_full, lambda c: HISTORY_START)
    if need_tail:
        if verbose:
            print(f"[data] 최신 구간 갱신: {len(need_tail)}종목")
        # 최근 몇 거래일은 장중/수정 반영을 위해 다시 받아 덮어쓴다
        run(need_tail, lambda c: (data[c].index.max() - pd.Timedelta(days=10)).strftime("%Y-%m-%d"))

    return {k: v for k, v in data.items() if not v.empty}
