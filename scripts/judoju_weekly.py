"""토 08:00 (KST) — 주간 복기. 지난 월~금의 주도주를 정리한다.

judoju.py 가 매일 쌓아둔 스냅샷을 읽어 세 가지를 본다.

    1. 주도 섹터    어떤 테마에 돈이 몰렸고, 주 후반으로 가며 강해졌나 식었나
    2. 주도주 성적표 그날 잡힌 종목을 그날 샀으면 금요일에 어떻게 됐나
    3. 다음 주      추세가 살아있는 종목과, 스스로 답해볼 질문

3번은 예측이 아니다. 이 스크립트는 다음 주를 모른다. '아직 이평선 위다',
'금요일에 거래대금이 식었다' 같은 셀 수 있는 사실만 내놓고, 그걸로 무엇을
할지는 질문으로 남긴다.

토요일 작업이라 예약 지연이 문제되지 않는다. judoju 본체는 12:00 스냅샷을
정각에 찍어야 해서 repository_dispatch 가 필요하지만, 이쪽은 토요일 안에만
오면 되므로 GitHub 예약(schedule)으로 충분하다.

데이터 한계
  · 거래대금 순위는 소급 조회가 안 된다. judoju.py 가 안 돌아간 날의 순위는
    영영 복구되지 않으므로, 몇 거래일치로 쓴 리포트인지 머리에 항상 적는다.
  · judoju_state.json 은 10거래일만 남긴다(KEEP_DAYS).
  · 이쪽 수집은 12:00 슬롯뿐이다. 장중 순위라 마감 순위와 다르다.
  · themes_seen 을 쌓지 않으므로 '테마 N일째'는 표시되지 않는다.
  · 수익률은 네이버 일봉에서 그때그때 다시 가져온다. 실제 종가 기준이다.
"""

import html as H
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judoju as J                                    # noqa: E402
from common import telegram, timeutil                 # noqa: E402

THEMES_PATH = J.THEMES_PATH

TOP_THEMES = 4          # 리포트에 올릴 섹터 수
TRACK_MAX = 14          # 성적을 추적할 종목 수 = 일봉 API 호출 수
CORE_DAYS = 4           # 이만큼 등장했으면 '그 주의 주도주'로 본다
THEME_NAME = 13         # 섹터명 표시 길이
COOL_OFF = 50           # 금요일 거래대금이 주간 최대의 이 % 미만이면 '식음'
STALE_AGE = 30          # 주도 테마로 잡힌 지 이만큼 지났으면 '오래됨'
FRESH_AGE = 3           # 이 이내면 '새 테마'
NEW_LISTING = 20        # 일봉이 이보다 적으면 상장 직후로 보고 표시한다


# --------------------------------------------------------------- 표시 보조
# judoju.py 에 있는 것도 있고 없는 것도 있다(맥판에는 clip/plain/theme_age 가
# 있고 life-bot 판에는 없다). 양쪽에서 같은 파일이 돌아야 하므로 여기서 갖춘다.

def clip(text, n):
    """문장 중간에 끊지 않는다. 'UHVCVD), ALMO(ALD' 같은 꼴을 피한다."""
    text = str(text).strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    for sep in (". ", ", ", " "):
        i = cut.rfind(sep)
        if i > n * 0.5:
            return cut[:i].rstrip(" ,.") + "…"
    return cut + "…"


def plain(text):
    """콘솔용. 태그를 걷고 &amp; 같은 실체참조를 원문자로 되돌린다."""
    return H.unescape(re.sub(r"</?[bi]>", "", text))


def theme_age(state, ymd, name):
    """이 테마가 주도 테마로 처음 잡힌 뒤 며칠째인가.

    themes_seen 을 쌓는 쪽(맥판)에서만 셀 수 있다. 없으면 None 을 주고,
    리포트에서는 나이를 아예 빼 버린다. 10거래일치 기록으로 '며칠째'를
    추정해서 적으면 틀린 숫자를 사실처럼 보여주게 된다.
    """
    first = (state.get("themes_seen") or {}).get(name)
    if not first:
        return None
    try:
        return (datetime.strptime(ymd, "%Y%m%d")
                - datetime.strptime(first, "%Y%m%d")).days
    except ValueError:
        return None


# ------------------------------------------------------------------ 주 범위

def week_range(today):
    """오늘 기준 '직전에 끝난 주'의 월요일·금요일.

    토요일에 돌리는 게 기본이지만 금~화 아무 때나 돌려도 같은 주를 가리킨다.
    금요일 장 마감 뒤에 손으로 돌리는 경우가 있어 금요일은 그 주에 포함시킨다
    (장중에 돌리면 금요일치가 미완성인 채로 섞이니 마감 뒤에 쓸 것).
    """
    friday = today - timedelta(days=(today.weekday() - 4) % 7)
    return friday - timedelta(days=4), friday


def last_slot(day):
    """하루치에서 종가에 가장 가까운 슬롯. 1500 이 없으면 1200, 없으면 0930.

    life-bot 판은 12:00 슬롯만 쌓는다. 장중 순위라 마감 순위와 다르지만,
    '그 주에 누가 주도했나'를 가리는 데는 쓸 수 있다. 수익률은 어차피
    일봉에서 따로 가져온다.
    """
    for s in ("1500", "1200", "0930"):
        if s in day:
            return s, day[s]
    return None, None


def collect(state, ymds):
    out = {}
    for y in ymds:
        day = (state.get("days") or {}).get(y)
        if not day:
            continue
        _slot, cur = last_slot(day)
        if cur and cur.get("snap"):
            out[y] = cur["snap"]
    return out


# ------------------------------------------------------------------ 1. 섹터

def week_themes(snaps, cmap, state):
    """매일의 lead_themes() 판정을 주간으로 합친다.

    주간 집계 로직을 새로 만들지 않는다. 하루 단위 판정은 이미 '거래대금이
    실렸는가'까지 보도록 다듬어져 있으니, 그걸 누적하는 쪽이 매일 받던
    리포트와 말이 어긋나지 않는다.
    """
    have = sorted(snaps)
    th = {}
    for y in have:
        for name, _cnt in J.lead_themes(cmap, snaps[y]):
            t = th.setdefault(name, {"days": [], "money": 0,
                                     "per_day": {}, "stocks": {}})
            t["days"].append(y)
            for r in snaps[y]:
                if name in (cmap.get(r[1]) or [])[:3]:
                    t["money"] += r[5]
                    t["per_day"][y] = t["per_day"].get(y, 0) + r[5]
                    t["stocks"][r[1]] = t["stocks"].get(r[1], 0) + r[5]

    half = max(1, len(have) // 2)
    early, late = set(have[:half]), set(have[-half:])
    rows = []
    for name, t in th.items():
        lead = max(t["stocks"], key=t["stocks"].get)
        lead_name = next((r[2] for y in have for r in snaps[y] if r[1] == lead), lead)
        e, l = len(early & set(t["days"])), len(late & set(t["days"]))
        peak = max(t["per_day"].values()) if t["per_day"] else 0
        rows.append({
            "name": name,
            "days": len(t["days"]),
            "money": t["money"],
            "trend": "↗ 강화" if l > e else "↘ 약화" if l < e else "→ 유지",
            "lead": lead, "lead_name": lead_name,
            "age": theme_age(state, have[-1], name),
            # 금요일에 등장조차 안 했으면 비율이 아니라 '이탈'이다. 0% 로 적으면
            # '거래대금이 0원' 처럼 읽혀서 뜻이 달라진다.
            "fri_pct": None if have[-1] not in t["per_day"] else (
                t["per_day"][have[-1]] / peak * 100 if peak else 0),
        })
    return sorted(rows, key=lambda x: (-x["days"], -x["money"]))


# ---------------------------------------------------------------- 2. 주도주

def week_stocks(snaps):
    """그 주에 한 번이라도 상위 30 에 든 종목."""
    seen = {}
    for y in sorted(snaps):
        for r in snaps[y]:
            s = seen.setdefault(r[1], {"name": r[2], "days": [], "amt": 0, "rank": 99})
            s["days"].append(y)
            s["amt"] += r[5]
            s["rank"] = min(s["rank"], r[0])
    return seen


def score(code, info, mon, fri):
    """그날 잡힌 가격에 샀다면 금요일에 어땠나.

    기준을 '월요일 시가'가 아니라 '처음 상위 30 에 뜬 날의 종가'로 잡은 건,
    이 프로그램이 실제로 그날 알려준 가격이 그것이기 때문이다. 월요일 시가로
    재면 수요일에 처음 잡힌 종목의 성적에 이틀치 남의 상승이 섞인다.
    """
    bars = J.fetch_daily(code, days=60)
    if len(bars) < 2:
        return None
    by_day = {b["d"]: b for b in bars}
    first = info["days"][0]
    entry = by_day.get(first)
    week = [b for b in bars
            if mon.strftime("%Y%m%d") <= b["d"] <= fri.strftime("%Y%m%d")]
    if not entry or not week:
        return None

    last = week[-1]
    close = [b["c"] for b in bars]
    high = max(b["h"] for b in week)

    # 상장 직후 종목은 이동평균선 자체가 없다. 없는 걸 있는 척하지 않는다.
    if len(close) >= 8:
        ma5, ma8 = sum(close[-5:]) / 5, sum(close[-8:]) / 8
        pos = "5일선↑" if last["c"] >= ma5 else "8일선↑" if last["c"] >= ma8 else "이탈"
    elif len(close) >= 5:
        pos = "5일선↑" if last["c"] >= sum(close[-5:]) / 5 else "이탈"
    else:
        pos = "판정불가"

    return {
        "code": code, "name": info["name"], "days": len(info["days"]),
        "bars": len(close), "first": first, "rank": info["rank"],
        "ret": (last["c"] / entry["c"] - 1) * 100,
        "off_high": (last["c"] / high - 1) * 100,
        "pos": pos,
        "alive": pos in ("5일선↑", "8일선↑"),
    }


# ---------------------------------------------------------------- 3. 생각거리

def questions(themes, rows, core_n):
    """데이터에서 뽑아낸 질문. 미리 적어둔 문장이 아니라 그 주의 사실에서 나온다.

    이름 뒤에 조사를 붙이지 않고 '이름 — 서술' 꼴로 쓴다. '로봇가', '보안주이'
    같은 꼴을 피하려면 받침을 봐야 하는데, 테마명은 영문·숫자·말줄임으로도
    끝나서 규칙이 안 선다. 줄표가 조사보다 읽기도 낫다.

    같은 규칙이 두 번 걸리면 한 번만 쓴다. 49일째와 51일째를 나란히 물어봐야
    답이 같다.
    """
    qs, used = [], set()

    def add(rule, text):
        if rule not in used:
            used.add(rule)
            qs.append(text)

    for t in themes[:TOP_THEMES]:
        nm = clip(J.short(t["name"]), THEME_NAME)
        age = t["age"]
        if age is not None and age >= STALE_AGE and t["days"] >= 3:
            add("stale", f"{nm} — 주도 테마로 잡힌 지 {age}일째다. "
                         f"재료가 아직 새로운가, 뒤늦게 따라붙는 중인가?")
        elif age is not None and 0 <= age <= FRESH_AGE:
            add("fresh", f"{nm} — 이번 주 새로 올라왔다. 다음 주에도 돈이 들어올까?")
        elif t["fri_pct"] is None:
            add("gone", f"{nm} — 금요일엔 상위 30에서 사라졌다. 그 돈은 어디로 갔나?")
        elif t["fri_pct"] < COOL_OFF:
            add("cool", f"{nm} — 금요일 거래대금이 주간 최대의 {t['fri_pct']:.0f}%다. "
                        f"쉬어가는 눌림인가, 끝난 건가?")

    broke = [r for r in rows if r["days"] >= core_n and r["pos"] == "이탈"]
    if broke:
        nm = ", ".join(J.short(r["name"]) for r in broke[:3])
        add("broke", f"{nm} — {core_n}일 넘게 상위에 있다가 이평선을 내줬다. "
                     f"테마 전체가 밀린 건가, 이 종목만 밀린 건가?")

    strong = [r for r in rows if r["alive"] and r["off_high"] > -5 and r["ret"] > 0]
    if strong:
        nm = ", ".join(J.short(r["name"]) for r in strong[:3])
        add("strong", f"{nm} — 주 고점 근처에서 금요일을 마쳤다. "
                      f"다음 주 눌림을 기다릴 것인가, 이미 늦은 것인가?")
    return qs[:4]


# ------------------------------------------------------------------ 리포트

def name_cell(r, width=9):
    """표시용 종목명. 정렬 폭은 escape 전 글자수로 재고(&amp; 가 5글자로 세지
    않도록), 상장 직후면 몇 봉짜리인지 밝힌다."""
    nm = J.short(r["name"])
    pad = " " * max(0, width - len(nm))
    tail = f" <i>상장{r['bars']}봉</i>" if r["bars"] < NEW_LISTING else ""
    return J.esc(nm) + pad + tail


def build(state, cmap, today):
    mon, fri = week_range(today)
    ymds = [(mon + timedelta(days=i)).strftime("%Y%m%d") for i in range(5)]
    snaps = collect(state, ymds)
    head = f"📊 <b>주간 복기</b>  {mon:%m/%d}~{fri:%m/%d}"
    if not snaps:
        return [], (f"{head}\n\n이 주의 스냅샷이 하나도 없습니다. "
                    f"수집이 돌지 않았거나 휴장주입니다.")

    have = sorted(snaps)
    themes = week_themes(snaps, cmap, state)
    seen = week_stocks(snaps)

    track = sorted(seen.items(), key=lambda x: (-len(x[1]["days"]), -x[1]["amt"]))
    rows = []
    for code, info in track[:TRACK_MAX]:
        r = score(code, info, mon, fri)
        if r:
            rows.append(r)
    by_code = {r["code"]: r for r in rows}

    L = [head]
    if len(have) < 5:
        # '빠진 날'이라고만 쓰면 휴장일이 수집 실패로 읽힌다. 이 스크립트는
        # 둘을 구분할 수 없다 — 휴장일 달력이 없고, 상태 파일에도 '그날 장이
        # 열렸는지'가 기록되지 않는다. 그래서 단정하지 않고 둘 다 적는다.
        miss = ", ".join(f"{y[4:6]}/{y[6:]}" for y in ymds if y not in snaps)
        L.append(f"<i>{len(have)}일치로 씀 — 없는 날: {miss} "
                 f"(휴장 또는 수집 누락)</i>")
    else:
        L.append("<i>5거래일 모두 수집</i>")

    # --- 1
    L.append("\n━━ <b>1. 주도 섹터</b>")
    if themes:
        medal = ("🥇", "🥈", "🥉", "4️⃣")
        for i, t in enumerate(themes[:TOP_THEMES]):
            age = f" · {t['age']}일째" if t["age"] is not None else ""
            L.append(f"{medal[i]} <b>{J.esc(clip(J.short(t['name']), THEME_NAME))}</b>"
                     f"  {t['days']}일 · {J.fmt_amt(t['money'])}{age}")
            lr = by_code.get(t["lead"])
            ret = f" {lr['ret']:+.1f}%" if lr else ""
            heat = ("금요일 이탈" if t["fri_pct"] is None
                    else f"금요일 열기 {t['fri_pct']:.0f}%"
                         + ("  식음" if t["fri_pct"] < COOL_OFF else ""))
            L.append(f"    대표 {J.esc(J.short(t['lead_name']))}{ret} · "
                     f"{t['trend']} · {heat}")
    else:
        L.append("  주도 테마로 잡힌 것 없음 — 테마가 아니라 개별 종목이 움직인 주다.")

    # --- 2
    # 수집된 날이 4일 미만이면 '4일 이상'은 성립하지 않는다. 그대로 두면 전부
    # '그 외'로 떨어져서, 2거래일치 리포트가 주도주가 없었던 주처럼 읽힌다.
    core_n = min(CORE_DAYS, len(have))
    core = [r for r in rows if r["days"] >= core_n]
    rest = [r for r in rows if r["days"] < core_n]
    core_title = (f"{core_n}거래일 내내 상위30" if core_n == len(have)
                  else f"{core_n}일 이상 버틴 종목")
    L.append("\n━━ <b>2. 주도주 성적표</b>")
    L.append(f"<i>상위30 등장 {len(seen)}종목 중 {len(rows)}종목 추적 · "
             f"처음 잡힌 날 종가 → 금요일 종가</i>")
    for title, group in ((core_title, core), ("그 외", rest)):
        if not group:
            continue
        L.append(f"\n<b>{title}</b>")
        for r in sorted(group, key=lambda x: -x["ret"]):
            L.append(f"  {name_cell(r)} <b>{r['ret']:+.1f}%</b>"
                     f"  고점{r['off_high']:+.0f}%  {r['pos']}")

    # --- 3
    L.append("\n━━ <b>3. 다음 주로 넘어가는 것</b>")
    alive = [r for r in rows if r["alive"]]
    L.append(f"  추세 유지(금요일 종가가 이평선 위) <b>{len(alive)}/{len(rows)}</b>")
    if alive:
        shown = ", ".join(J.esc(J.short(r["name"])) for r in alive[:8])
        more = f" 외 {len(alive) - 8}종목" if len(alive) > 8 else ""
        L.append(f"    {shown}{more}")
    nx = J.expiry_info(fri + timedelta(days=3))
    L.append(f"  📅 다음 만기 {nx['date']:%m/%d}(목) D-{nx['days']}"
             + ("  ※ 동시만기" if nx["quad"] else ""))

    qs = questions(themes, rows, core_n)
    if qs:
        L.append("\n<b>스스로 답해볼 것</b>")
        for q in qs:
            L.append(f"  ❓ {J.esc(q)}")

    L.append("\n<i>셀 수 있는 사실만 적었습니다. 다음 주 예측은 없습니다.</i>")
    return rows, "\n".join(L)


def main() -> int:
    state = J.load_state()
    cmap = {}
    if THEMES_PATH.exists():
        cmap = json.loads(THEMES_PATH.read_text(encoding="utf-8")).get("map", {})
    if not cmap:
        print("[weekly] 테마 맵이 없습니다. judoju.py 가 먼저 한 번 돌아야 합니다.",
              file=sys.stderr)
        return 1

    _rows, text = build(state, cmap, timeutil.today())
    print(plain(text))
    if "--dry" in sys.argv:
        print("\n[weekly] --dry: 텔레그램으로 보내지 않았습니다")
        return 0
    return 0 if telegram.send(text) else 1


if __name__ == "__main__":
    sys.exit(main())
