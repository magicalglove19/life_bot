"""
파이프라인 모듈
---------------
유니버스 -> 일봉 로드 -> 월봉 변환 -> 신호 계산 까지의 공통 준비 절차.
스크리너와 백테스터가 같은 데이터/신호를 공유하도록 한 곳에서 처리한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import pandas as pd

from .config import ScreenConfig
from . import data as data_mod
from . import screener as screener_mod
from . import universe as universe_mod


@dataclass
class Prepared:
    universe: "pd.DataFrame"
    daily: Dict[str, "pd.DataFrame"]
    monthly: Dict[str, "pd.DataFrame"]
    signals: Dict[str, "pd.DataFrame"]
    names: Dict[str, str]
    markets: Dict[str, str]


def prepare(markets: List[str],
            source: str = "auto",
            start: str = "2010-01-01",
            end: Optional[str] = None,
            workers: int = 4,
            refresh: bool = False,
            scfg: Optional[ScreenConfig] = None,
            fill_names: bool = True,
            as_of: Optional[str] = None,
            offline: bool = False,
            verbose: bool = True) -> Prepared:
    """
    offline=True 면 네트워크 조회를 전혀 하지 않고 캐시(cache/daily)와
    유니버스 CSV(data/universe)만 사용한다. 시세 갱신 없이 결과만 다시 볼 때 쓴다.
    """
    scfg = scfg or ScreenConfig()
    end = end or pd.Timestamp.today().strftime("%Y-%m-%d")

    if offline:
        data_mod.OFFLINE = True
        if source == "auto":
            source = "offline"          # data/universe -> cache/universe 순으로만 조회

    uni = universe_mod.get_universe(markets, source=source, verbose=verbose)
    if fill_names and not offline:
        uni = universe_mod.fill_names(uni)
        # 다음 실행에서 오프라인으로도 쓸 수 있게 유니버스를 CSV 로 남긴다
        for mk in uni["market"].unique():
            try:
                universe_mod.save_universe(uni, mk, to_cache=True)
            except Exception:                               # noqa: BLE001
                pass

    if verbose:
        print(f"[data] 일봉 로드: {len(uni)}종목 ({start} ~ {end})")
    daily = data_mod.load_many(uni["ticker"], start, end,
                               refresh=refresh, workers=workers, verbose=verbose)

    # --- 데이터 커버리지 점검 -------------------------------------------
    # pykrx 무료 백엔드는 최근 약 3,000거래일(≈12년)까지만 제공한다.
    # 요청 구간보다 늦게 시작하면 60개월선/백테스트 시작 시점이 밀리므로 경고한다.
    if daily:
        earliest = min(df.index.min() for df in daily.values())
        common = pd.Series([df.index.min() for df in daily.values()]).median()
        if common > pd.Timestamp(start) + pd.Timedelta(days=45) and verbose:
            print(f"  [warn] 요청 시작일 {start} 이지만 실제 데이터는 "
                  f"{common:%Y-%m} 부터입니다(가장 이른 종목 {earliest:%Y-%m}).")
            print("         pykrx 무료 백엔드는 최근 약 3,000거래일까지만 제공합니다.")
            print("         => 60개월선이 완성되는 시점 이후로 백테스트 시작일을 잡으세요"
                  " (KRX 계정 설정 시 더 긴 히스토리 사용 가능).")

    monthly = data_mod.monthly_map(daily, drop_partial=True, as_of=as_of or end)
    signals = screener_mod.build_signal_table(monthly, scfg, verbose=verbose)

    names = dict(zip(uni["ticker"], uni["name"]))
    mkts = dict(zip(uni["ticker"], uni["market"]))
    return Prepared(universe=uni, daily=daily, monthly=monthly,
                    signals=signals, names=names, markets=mkts)
