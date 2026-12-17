"""
판별 기준 설정
--------------
[역사적 거래량 조건]
1. 거래량 기준 : 주봉/월봉에서 '근 N년 이내 최대 수준' 거래량
2. 발생 위치   : 직전 고점 대비 충분히 하락한 바닥권
3. 적용 대상   : 시가총액 상위 우량주
[활용법]
4. 바닥권 역사적 거래량 확인 -> 150일/200일선 눌림목에서 손익비 높게 매수
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple


@dataclass
class Config:
    # ---- 1. 거래량 기준 -------------------------------------------------
    timeframes: Tuple[str, ...] = ("W", "M")  # 주봉, 월봉 둘 다 검사
    min_record_years: float = 3.0     # 최소 'N년 만의 최대 거래량' 이어야 인정
    near_max: float = 0.90            # 과거 최대치의 90% 이상이면 '최대 수준'으로 인정
    min_vol_multiple: float = 3.0     # 직전 1년 거래량 중앙값 대비 최소 배수
    min_history_years: float = 3.0    # 판단에 필요한 최소 상장(데이터) 기간

    # ---- 2. 발생 위치(바닥권) --------------------------------------------
    peak_lookback_years: float = 3.0  # 고점을 찾을 기간
    min_drawdown: float = 0.30        # 고점 대비 최소 하락률(스파이크 직전 저점 기준)
    max_rise_from_low: float = 1.00   # 스파이크 직전 가격이 1년 저점 대비 2배 이내(상승 중간 제외)
    max_close_vs_peak: float = 0.90   # 스파이크 봉 종가가 고점의 90% 이하(이미 회복한 자리 제외)

    # ---- 3. 대상 종목 ----------------------------------------------------
    min_marcap: float = 1.0e12        # 시가총액 하한(원) - 기본 1조
    markets: Tuple[str, ...] = ("KOSPI", "KOSDAQ")
    exclude_bio: bool = True          # 바이오/제약(변동성 큰 테마) 제외

    # ---- 4. 활용법(이평선 눌림) ------------------------------------------
    recent_months: int = 20           # 최근 몇 개월 안의 스파이크를 '살아있는 신호'로 볼지
    ma_periods: Tuple[int, int] = (150, 200)
    zone_below: float = -0.10         # 이평선 아래 -10% 까지 눌림 구간
    zone_above: float = 0.05          # 이평선 위 +5% 까지 눌림 구간
    invalid_below_low: float = 0.05   # 주봉 종가가 스파이크 저점을 5% 넘게 깨면 신호 무효(손절)
    horizon_months: int = 24          # 사례 검증 시 보유 기간 상한
    cluster_gap_bars: dict = field(default_factory=lambda: {"W": 13, "M": 3})

    # ---- 5. 매수 타점 (histvol/setups.py) --------------------------------
    # [핵심] 150~200일선 눌림: 스파이크 후 상승했다가 고점 대비 이만큼 조정받고 이평선 구간에 들어옴
    core_min_pullback: float = 0.12
    # 손절 = 스파이크 저점 -5% (세력 매집 바닥 이탈). 이평선 -12%/-20% 손절보다 과거 성과가 좋았음
    min_stop_gap: float = 0.08        # 손절가는 진입가보다 최소 8% 아래(너무 촘촘한 손절 방지)
    max_stop_gap: float = 0.25        # 손절가는 진입가보다 최대 25% 아래(바닥이 너무 멀면 -25%에서 끊음)
    # [초입] 200일선 회복: 200일선 +3% 위로 강하게 올라탄 뒤 15거래일 안에
    reclaim_strength: float = 0.03
    reclaim_days: int = 15
    reclaim_max_above: float = 0.15   # 200일선 +15% 넘게 떨어져 있으면 '초입'이 아님
    dry_volume_ratio: float = 0.60    # '거래량 마른 음봉' = 20일 평균 거래량의 60% 이하
    # [50일선 눌림] 50일선 > 200일선 상태에서 60일 고점 대비 10% 이상 조정 후 50일선 ±3%
    ma50_band: float = 0.03
    ma50_min_pullback: float = 0.10
    # [박스권] 200일선 아래 60거래일 박스(폭 8~35%)의 하단 25% 구간
    box_days: int = 60
    box_width: Tuple[float, float] = (0.08, 0.35)
    box_buy_pos: float = 0.25
    # [돌파] 60거래일 넘게 못 넘던 1년 고점을 50일 평균의 2배 거래량으로 종가 돌파
    breakout_base_days: int = 60
    breakout_volume: float = 2.0
    breakout_stop: float = 0.07       # 손절 = 돌파한 전고점 -7%

    def describe(self) -> str:
        tf = "/".join({"W": "주봉", "M": "월봉"}[t] for t in self.timeframes)
        return "\n".join([
            f"  1) 거래량 : {tf} 기준 {self.min_record_years:g}년 이상 만의 최대 수준"
            f"(과거 최대의 {self.near_max:.0%} 이상) & 1년 중앙값의 {self.min_vol_multiple:g}배 이상",
            f"  2) 위치   : {self.peak_lookback_years:g}년 고점 대비 -{self.min_drawdown:.0%} 이상 하락,"
            f" 1년 저점 대비 +{self.max_rise_from_low:.0%} 이내(상승 중간 제외)",
            f"  3) 대상   : {'/'.join(self.markets)} 시가총액 {self.min_marcap/1e8:,.0f}억 이상"
            + (" (바이오/제약 제외)" if self.exclude_bio else ""),
            f"  4) 활용   : 최근 {self.recent_months}개월 내 신호 -> {self.ma_periods[0]}/{self.ma_periods[1]}일선"
            f" {self.zone_below:+.0%}~{self.zone_above:+.0%} 눌림 구간 매수",
            "  5) 타점   : ★150~200일선 눌림(핵심) · 200일선 아래 박스 하단 · 200일선 회복 초입"
            " · 50일선 눌림 · 전고점 돌파",
        ])
