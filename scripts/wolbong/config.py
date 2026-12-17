"""
설정(Configuration) 모듈
-----------------------
사양서 2.2 ~ 2.4 의 모든 규칙을 파라미터로 노출한다.
전략 튜닝은 이 파일의 기본값 또는 CLI 옵션만 바꾸면 된다.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import List, Optional, Tuple


# --------------------------------------------------------------------------
# 2.2 조건 검색식 + 2.3 디테일 필터
# --------------------------------------------------------------------------
@dataclass
class ScreenConfig:
    """월봉 스크리닝 조건."""

    # --- 이동평균선 ---
    ma_short: int = 5              # 5개월 이평선
    ma_long: int = 60              # 60개월 이평선(중장기 역배열 판별용)
    ma_long_min_periods: int = 36  # 상장 3년 미만 종목까지 버리지 않기 위한 최소 표본
    min_monthly_bars: int = 12     # 이보다 월봉이 적으면 아예 평가 제외

    # --- 조건 A~E (2.2) ---
    # A/B/C: 0,1,2봉 전 종가가 5개월선 위 / D: 3봉 전 종가가 5개월선 아래
    above_months: int = 3          # 연속 안착 개월 수 (기본 3 = A,B,C)
    require_below_long_ma: bool = True   # 조건 E: 종가 < 60개월선 (역배열 바닥권만)

    # --- 2.3 디테일 필터: 조용한 돌파 선호 ---
    use_quiet_breakout_filter: bool = True
    max_avg_3m_return: float = 0.20    # 최근 3개월 월봉 수익률 '평균' 상한 (20%)
    max_single_month_return: float = 0.60  # 한 달에 이 이상 급등(장대양봉)했으면 제외

    # --- 2.3 디테일 필터: 음봉 / 긴 윗꼬리 배제 ---
    use_candle_filter: bool = True
    max_upper_wick_ratio: float = 0.50  # (고가-몸통상단)/(고가-저가) 가 이 이상이면 위꼬리 과다
    max_bearish_body: float = 0.10      # 음봉 몸통이 시가 대비 -10% 이상이면 강한 매도세로 간주

    # --- 유동성 필터(잡주/거래정지 배제 보조) ---
    min_avg_month_volume: float = 0.0   # 최근 3개월 평균 월 거래량 하한 (0 = 미사용)

    def describe(self) -> str:
        return "\n".join(f"  {k:<26} = {v}" for k, v in asdict(self).items())


# --------------------------------------------------------------------------
# 2.3 매수 실행 + 2.4 매도/자금관리
# --------------------------------------------------------------------------
@dataclass
class BacktestConfig:
    """
    백테스트 실행 조건 (매수 전용).

    ※ 매도 기준은 이 프로그램에서 제외했습니다. 매도는 사용자가 직접 판단합니다.
       기본 동작은 '매수 후 계속 보유'이며, hold_months 를 지정하면
       측정 목적의 기계적 보유기간 종료만 수행합니다.
    """

    # --- 기간 / 자본 ---
    start: str = "2018-01-01"
    end: Optional[str] = None            # None = 오늘
    initial_capital: float = 100_000_000  # 1억원

    # --- 포지션 사이징 ---
    max_positions: int = 30              # 매도가 없으므로 슬롯을 넉넉히 잡는다
    position_pct: float = 0.05           # 신규 1종목당 (평가금액 대비) 투입 비중
    min_order_amount: float = 500_000    # 이보다 작은 주문은 스킵
    entry_tranches: int = 3              # 분할 매집 횟수(익월 초 N영업일에 걸쳐 매수)
    rank_by: str = "quiet"               # 후보 초과 시 우선순위: quiet | momentum | random

    # --- 거래비용 ---
    commission: float = 0.00015          # 매매 수수료 (편도 0.015%)
    slippage: float = 0.0010             # 슬리피지 0.1%
    sell_tax: float = 0.0018             # 증권거래세 + 농특세 (매도 시 0.18%)

    # --- 보유 (매도 규칙 아님) ---
    hold_months: Optional[int] = None    # None = 종료일까지 보유. 숫자면 N개월 후 기계적 청산

    # --- 실행 방식 ---
    execute_on_next_open: bool = True    # 종가 신호 -> 다음날 시가 체결(현실적)
    benchmark_ticker: str = "069500"     # KODEX 200 (벤치마크 비교용)

    def describe(self) -> str:
        return "\n".join(f"  {k:<26} = {v}" for k, v in asdict(self).items())
