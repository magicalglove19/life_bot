"""평일 10:01~15:01 매시 — 듀퐁 1시간봉 박스 돌파 (국내, 관찰 단계).

방금 마감된 1시간봉 하나를 판정한다. 일이 없어도 매 정각 '신호 없음'과 보유 현황을 짧게 보낸다. 직전 7거래일 박스를 거래량 1.5배로 뚫고
20일선 위에서 마감하면 매수 신호. 신호는 가상으로 매매해 장부에 남기고,
1차 목표·손절·최종 목표·시간 청산·돌파 실패를 그때그때 알린다.

  10:01 → 09시 봉   11:01 → 10시 봉   …   15:01 → 14시 봉 (장 마감 전 매수 가능)

판정 로직과 백테스트는 원본(2026 듀퐁 매매법/README.md)에 있다.
"""
import datetime as dt
import html
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import telegram
from dupont import live, naver
from dupont import universe

logging.getLogger("yfinance").setLevel(logging.CRITICAL)   # 코스닥을 .KS 로 먼저 찔러 보는 404 소음

KST = dt.timezone(dt.timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
TOP300 = ROOT / "data" / "kr_top300.json"
STATE = Path(os.environ.get("DUPONT_STATE", ROOT / "data" / "dupont_state.json"))
SIM = os.environ.get("DUPONT_SIM") == "1"     # --asof 재현 때 상태 파일을 이어 쓴다 (발송은 안 함)
CACHE = Path(__file__).resolve().parent / "cache" / "dupont"

MAX_STOP = float(os.environ.get("DUPONT_MAX_STOP", "0.08"))   # 손절은 POC, 단 진입가 -8% 보다 멀면 -8%
MAX_PER_DAY = int(os.environ.get("DUPONT_MAX_PER_DAY", "2"))   # 하루 새 신호 상한 (거래량 배수 큰 순)
WORKERS = 4

# 실행 창. 마지막 판정은 15:01 (14시 봉), 15시 봉 관리는 다음 날 10:01 에 반영된다.
WINDOW_START = (10, 0)
WINDOW_END = (15, 45)
# 방금 마감된 봉이 이보다 오래됐으면 새 신호를 내지 않는다 (트리거가 늦게 왔을 때 지난 봉으로 신호 금지).
STALE_MIN = 50
# 시장 국면: KODEX 200 이 전일 기준 20일선 아래면 신호에 경고만 붙인다 (막지는 않음).
# 2026-10~11 급락장(-30%) 관찰에서 신호가 대부분 손실이었지만, 백테스트 3년에서는 필터 효과가 엇갈려 확정하지 않았다.
BENCH = "069500"
# 급락장: KODEX 200 전일 종가가 최근 60거래일 최고 종가보다 이만큼 넘게 빠져 있으면 새 매수 신호를 보내지 않고
# 장부에만 남긴다 (muted). 2026-12-17 재검증에서 이 구간 신호는 비용 후 평균 -0.24R (173건, 급락 사례는 몇 번뿐).
CRASH_DD = float(os.environ.get("DUPONT_CRASH_DD", "0.20"))
CRASH_DAYS = 60


# ── 상태 ─────────────────────────────────────────────

def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"trades": [], "signals": {}}


def save_state(st: dict) -> None:
    # 끝난 거래는 최근 200건만 남긴다 (장부 요약용)
    open_ = [t for t in st["trades"] if t["status"] == "open"]
    done = [t for t in st["trades"] if t["status"] != "open"][-200:]
    st["trades"] = done + open_
    st["skipped"] = st.get("skipped", [])[-300:]
    days = sorted(st["signals"])[-30:]
    st["signals"] = {d: st["signals"][d] for d in days}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ── 종목 ─────────────────────────────────────────────

def yahoo_hourly(code: str, suffix: str | None, today: dt.date) -> pd.DataFrame:
    """어제까지의 1시간봉 (야후, 60일). 하루 한 번 받아 캐시한다."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{code}_{today:%Y%m%d}.pkl"
    if path.exists():
        return pd.read_pickle(path)
    df = pd.DataFrame()
    for sfx in ([suffix] if suffix else ["KS", "KQ"]):
        try:
            df = yf.Ticker(f"{code}.{sfx}").history(period="60d", interval="1h", auto_adjust=False)
        except Exception:
            df = pd.DataFrame()
        if not df.empty:
            break
    if not df.empty:
        df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        df = df[df["Volume"] > 0]
        df.index = df.index.tz_convert(KST)
    df.to_pickle(path)
    return df


def fetch(code: str, suffix: str | None, now: dt.datetime):
    try:
        y = yahoo_hourly(code, suffix, now.date())
        n = naver.hourly(code, now)
    except Exception as e:
        print(f"[dupont] {code} 시세 실패: {e}", file=sys.stderr)
        return code, None
    bars = live.merge_bars(y, n, now.date())
    # 신규 상장 등으로 시세가 하나도 없는 종목 (2026-10-18 본시스템즈 하나 때문에 판정 전체가 3주간 멈췄다)
    if bars.empty or not isinstance(bars.index, pd.DatetimeIndex):
        return code, None
    return code, live.completed(bars, now)


# ── 메시지 ───────────────────────────────────────────

def won(x: float) -> str:
    return f"{x:,.0f}"


def pct(a: float, b: float) -> str:
    return f"{(a / b - 1) * 100:+.1f}%"


def market_regime(bars, today: dt.date):
    """KODEX 200 의 전일 종가와 20일선. (종가, 20일선) 또는 시세가 없으면 None."""
    if bars is None:
        return None
    reg = live.regular(bars)
    c = reg["Close"].groupby(reg.index.date).last()
    c = c[c.index < today]
    if len(c) < 20:
        return None
    return float(c.iloc[-1]), float(c.iloc[-20:].mean())


def drawdown(bars, now: dt.datetime):
    """KODEX 200 전일 종가의 60거래일 최고 종가 대비 하락률 (예: -0.31). 시세가 없으면 None."""
    c = pd.Series(dtype=float)
    try:
        d = naver.daily(BENCH, now, 130)
        if not d.empty:
            c = pd.Series(d["Close"].values, index=d.index.date)
    except Exception as e:
        print(f"[dupont] KODEX 200 일봉 실패: {e}", file=sys.stderr)
    c = c[c.index < now.date()] if len(c) else c
    if len(c) < 20 and bars is not None:      # 일봉을 못 받으면 1시간봉(60일)으로 대신한다
        reg = live.regular(bars)
        c = reg["Close"].groupby(reg.index.date).last()
        c = c[c.index < now.date()]
    if len(c) < 20:
        return None
    return float(c.iloc[-1] / c.iloc[-CRASH_DAYS:].max() - 1)


def regime_line(rg) -> str | None:
    if rg and rg[0] < rg[1]:
        return f"⚠️ <b>시장 하락 국면</b> — KODEX 200 전일 {won(rg[0])}, 20일선 {won(rg[1])} 대비 {pct(rg[0], rg[1])}"
    return None


def signal_text(name, code, sig) -> str:
    stop = live.stop_price(sig["close"], sig["poc"], MAX_STOP)
    risk = sig["close"] - stop
    h = sig["time"].hour
    if stop > sig["poc"]:
        stop_lbl = f"손절 {won(stop)} ({pct(stop, sig['close'])} · 중앙선 {won(sig['poc'])} 은 {pct(sig['poc'], sig['close'])}로 멀어서)"
    else:
        stop_lbl = f"손절 {won(stop)} (중앙선, {pct(stop, sig['close'])})"
    lines = [
        f"🟢 <b>{html.escape(name)}</b> {code}",
        f"{h}시 봉 종가 {won(sig['close'])} — 7일 박스 상단 {won(sig['box_hi'])} 돌파",
        f"거래량 {sig['rv_box']:.1f}배{' 💪' if sig['rv_box'] >= 2 else ''} · 박스 폭 {sig['width_atr']:.1f} ATR"
        f" · POC 왕복 {sig['cross']}회",
        stop_lbl,
        f"1차 {won(sig['close'] + risk)} (+1R, 50%) · 최종 {won(sig['close'] + 3 * risk)} (+3R)",
    ]
    return "\n".join(lines)


def event_text(tr: dict, kind: str, info: dict) -> str:
    nm = f"<b>{html.escape(tr['name'])}</b>"
    h = info["time"].hour
    if kind == "fake":
        return (f"⚠️ {nm} 돌파 실패 경고 — {h}시 봉 종가 {won(info['close'])} 가 "
                f"박스 상단 {won(tr['level'])} 아래 (손절가 {won(tr['stop'] or live.stop_price(tr['signal_close'], tr['poc'], tr.get('max_stop')))} 은 그대로)")
    if kind == "cancel":
        return f"⛔ {nm} 진입 취소 — 다음 봉 시가가 이미 중앙선 아래"
    if kind == "t1":
        return (f"🎯 {nm} 1차 목표 {won(tr['t1'])} 도달 ({h}시 봉) — 50% 익절, "
                f"나머지 손절을 진입가 {won(tr['entry'])} 로")
    icon = {"최종목표": "✅", "시간청산": "⏱", "손절": "🛑", "갭손절": "🛑"}.get(tr["exit_reason"], "➖")
    extra = " — 오늘 종가 전 정리" if tr["exit_reason"] == "시간청산" else ""
    return (f"{icon} {nm} {tr['exit_reason']} {won(tr['exit_price'])} ({h}시 봉) · "
            f"<b>{tr['r']:+.2f}R</b>{extra}")


def ledger(st: dict) -> str:
    done = [t for t in st["trades"] if t["status"] == "closed"]
    op = [t for t in st["trades"] if t["status"] == "open"]
    if not done:
        return f"📒 가상 장부: 종료 0건 · 보유 {len(op)}건"
    r = [t["r"] for t in done]
    win = sum(x > 0 for x in r) / len(r) * 100
    return (f"📒 가상 장부: 종료 {len(r)}건 · 승률 {win:.0f}% · 평균 {sum(r) / len(r):+.2f}R"
            f" · 누적 {sum(r):+.1f}R · 보유 {len(op)}건")


def holdings(st: dict, ok: dict) -> str:
    """보유 중인 가상 매매의 지금 손익 (마지막으로 마감된 봉 종가 기준)."""
    out = []
    for t in st["trades"]:
        if t["status"] != "open" or t.get("muted"):     # 알리지 않은 신호는 보유 현황에도 안 띄운다
            continue
        nm = html.escape(t["name"])
        b = ok.get(t["code"])
        if t["entry"] is None or b is None or b.empty:
            out.append(f"{nm} 진입 대기")
            continue
        px = float(b["Close"].iloc[-1])
        r = (px - t["entry"]) / t["risk"]
        half = " · 50% 익절함" if t["half"] else ""
        out.append(f"{nm} {won(px)} ({pct(px, t['entry'])}, {r:+.2f}R{half})")
    return "💼 보유: " + " / ".join(out) if out else "💼 보유 없음"


# ── 실행 ─────────────────────────────────────────────

def main() -> int:
    dry = "--dry-run" in sys.argv
    force = "--force" in sys.argv or os.environ.get("DUPONT_FORCE") == "1"
    now = dt.datetime.now(KST)
    asof = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--asof=")), None)
    if asof:                                  # 테스트용: --asof=2026-10-02T11:01 (자동으로 --dry-run)
        now = dt.datetime.fromisoformat(asof).replace(tzinfo=KST)
        dry = True
    today = f"{now:%Y-%m-%d}"
    if "--warm" in sys.argv:                  # 장 전에 어제까지의 야후 1시간봉을 미리 받아 둔다
        names = universe.load(today, TOP300)
        with ThreadPoolExecutor(WORKERS) as ex:
            got = list(ex.map(lambda c: not yahoo_hourly(c, names[c][1], now.date()).empty, names))
        print(f"[dupont] 야후 캐시 {sum(got)}/{len(names)}종목")
        return 0

    if not (dry or force):
        if now.weekday() > 4:
            print(f"[dupont] 주말({now:%m/%d}) — 건너뜁니다.")
            return 0
        if not (WINDOW_START <= (now.hour, now.minute) <= WINDOW_END):
            print(f"[dupont] {now:%H:%M} KST 는 실행 창 밖 — 건너뜁니다.")
            return 0

    st = load_state()
    today = f"{now:%Y-%m-%d}"
    sent_today = st["signals"].setdefault(today, [])

    names = universe.load(today, TOP300)
    # 감시 목록에서 빠진 종목도 보유 중이면 끝까지 추적한다
    for tr in st["trades"]:
        if tr["status"] == "open" and tr["code"] not in names:
            names[tr["code"]] = (tr["name"], None, tr.get("uni", "base40"))
    with ThreadPoolExecutor(WORKERS) as ex:
        bars = dict(ex.map(lambda c: fetch(c, names[c][1], now), names))
    ok = {c: b for c, b in bars.items() if b is not None and not b.empty}
    print(f"[dupont] {now:%H:%M} 시세 {len(ok)}/{len(names)}종목", flush=True)

    # 1) 보유 중인 가상 매매 관리
    events, backlog = [], []
    for tr in st["trades"]:
        if tr["status"] == "open" and tr["code"] in ok:
            for kind, info in live.step(tr, ok[tr["code"]]):
                if tr.get("muted"):           # 급락장이라 안 보낸 신호 — 청산도 장부에만
                    continue
                if info["time"].date() < now.date():
                    # 봇이 멈춰 있던 동안 지나간 일 — 지금 일처럼 알리지 않고 날짜를 붙여 한 줄로 정산
                    what = {"t1": "1차 목표", "fake": "돌파 실패", "cancel": "진입 취소"}.get(kind) or tr["exit_reason"]
                    r = f" {tr['r']:+.2f}R" if kind == "exit" else ""
                    backlog.append(f"{html.escape(tr['name'])} {what} {info['time']:%m/%d}{r}")
                else:
                    events.append(event_text(tr, kind, info))
    if backlog:
        events.append("🗂 <i>멈췄던 기간 정산(장부 반영): " + " · ".join(backlog) + "</i>")

    # 2) 방금 마감된 봉 판정
    holding = {t["code"] for t in st["trades"] if t["status"] == "open"}
    cands, checked = [], 0
    for code, b in ok.items():
        reg = live.regular(b)
        if reg.empty or reg.index[-1].date() != now.date():
            continue
        end = reg.index[-1].to_pydatetime() + dt.timedelta(hours=1)
        if (now - end).total_seconds() / 60 > STALE_MIN and not force:
            continue
        key = f"{code}|{reg.index[-1]:%H}"
        if code in holding or key in sent_today:
            continue
        sig = live.evaluate(reg, len(reg) - 1)
        checked += 1
        if sig and sig["signal"]:
            cands.append((code, sig, key))
    cands.sort(key=lambda c: -c[1]["rv_box"])
    room = max(0, MAX_PER_DAY - sum(1 for k in sent_today if not k.startswith("~")))
    take, skipped = cands[:room], cands[room:]
    print(f"[dupont] 판정 {checked}종목 · 신호 {len(cands)} · 발송 {len(take)} · 상한 초과 {len(skipped)}"
          f" · 보유 이벤트 {len(events)}", flush=True)

    rg = market_regime(ok.get(BENCH), now.date())
    market = None if rg is None else ("down" if rg[0] < rg[1] else "up")
    dd = drawdown(ok.get(BENCH), now)
    crash = dd is not None and dd < -CRASH_DD
    print(f"[dupont] KODEX 200 60일 고점 대비 {'?' if dd is None else f'{dd:.1%}'} · 신호 발송 {'중지' if crash else '함'}", flush=True)
    sig_texts = []
    for code, sig, key in take:
        name, _, uni = names[code]
        if not crash:
            sig_texts.append(signal_text(name, code, sig))
        tr = live.new_trade(code, name, "", sig, MAX_STOP)
        tr["uni"], tr["market"], tr["muted"] = uni, market, crash
        st["trades"].append(tr)
        sent_today.append(key)
    for code, sig, key in skipped:
        sent_today.append("~" + key)          # 상한으로 거른 것도 같은 봉으로 다시 판정하지 않는다
        # 알림은 안 보내도 사후 검증(신호 후 1·3·5·10일 수익률) 표본으로 남긴다
        st.setdefault("skipped", []).append(dict(
            code=code, name=names[code][0], uni=names[code][2], signal_time=sig["time"].isoformat(),
            signal_close=float(sig["close"]), poc=float(sig["poc"]), rv_box=float(sig["rv_box"]),
            market=market))

    judged = [live.regular(b).index[-1] for b in ok.values()
              if not live.regular(b).empty and live.regular(b).index[-1].date() == now.date()]
    bar_lbl = f"{max(judged).hour}시 봉" if judged else "오늘 마감된 봉 없음(휴장?)"

    if not (sig_texts or events):
        # 일이 없어도 매 정각 짧게 알린다 — 봇이 살아 있다는 확인 겸 보유 현황
        if crash:
            head = (f"📐 듀퐁 {now:%H:%M} · {bar_lbl} 판정 — 🔇 급락장(KODEX 200 고점 대비 {dd * 100:.0f}%)이라 "
                    f"매수 신호 중지, 장부에만 기록 (이번 {len(cands)}건)")
        elif skipped:                         # 신호는 있었지만 하루 상한에 다 걸린 경우
            extra = ", ".join(html.escape(names[c][0]) for c, _, _ in skipped[:5])
            more = f" 외 {len(skipped) - 5}건" if len(skipped) > 5 else ""
            head = (f"📐 듀퐁 {now:%H:%M} · {bar_lbl} 판정 — 신호 {len(skipped)}건, "
                    f"하루 상한({MAX_PER_DAY}건) 도달로 장부에만 기록: {extra}{more}")
        else:
            head = f"📐 듀퐁 {now:%H:%M} · {bar_lbl} 판정 — 신호 없음 ({checked}종목)"
        body = "\n".join([head, holdings(st, ok), ledger(st)])
        if dry:
            print(body)
            if SIM:
                save_state(st)
            return 0
        ok_sent = telegram.send(body)
        save_state(st)
        return 0 if ok_sent else 1

    parts = [f"📐 <b>듀퐁 박스 돌파</b> {now:%m/%d %H:%M} · {bar_lbl} 판정 · 🧪 관찰 단계(가상 매매)"]
    if sig_texts:
        if regime_line(rg):
            parts.append(regime_line(rg))
        parts.append("\n\n".join(sig_texts))
        if skipped:
            extra = ", ".join(html.escape(names[c][0]) for c, _, _ in skipped[:5])
            more = f" 외 {len(skipped) - 5}건" if len(skipped) > 5 else ""
            parts.append(f"<i>하루 상한으로 제외(장부에만 기록): {extra}{more}</i>")
    if events:
        parts.append("\n".join(events))
    parts.append(holdings(st, ok) + "\n" + ledger(st))
    body = "\n\n".join(parts)

    if dry:
        print(body)
        if SIM:
            save_state(st)
        return 0
    if not telegram.send(body):
        save_state(st)          # 판정·장부는 남긴다 (같은 봉을 다시 보내지 않도록)
        return 1
    save_state(st)
    print("[dupont] 발송 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
