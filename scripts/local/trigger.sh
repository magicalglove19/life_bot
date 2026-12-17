#!/bin/bash
# GitHub 워크플로를 지금 즉시 실행시킨다 (repository_dispatch).
#
# 왜 필요한가 — GitHub의 예약(schedule) 실행은 이 레포 실측으로 2~4.6시간씩 밀린다.
# 이벤트 트리거는 몇 초 안에 실행되므로, 시각이 중요한 작업은 이 스크립트로 찌른다.
#
# 사용:
#   ./trigger.sh judoju 1200      # 주도주 12:00 슬롯
#   ./trigger.sh ma8-screener     # 유목민 스크리너
#
# 토큰은 맥 키체인에서 읽는다. 파일이나 셸 기록에 남지 않는다.
#   보관:  security add-generic-password -a "$USER" -s life-bot-github-pat -w
#   삭제:  security delete-generic-password -a "$USER" -s life-bot-github-pat

set -euo pipefail

REPO="magicalglove19/life_bot"
KEYCHAIN_SERVICE="life-bot-github-pat"

EVENT="${1:-}"
SLOT="${2:-}"

if [ -z "$EVENT" ]; then
  echo "사용법: $0 <워크플로 이벤트명> [슬롯]" >&2
  echo "  예: $0 judoju 1200" >&2
  exit 2
fi

# 실패를 로그에만 남기면 아무도 모른다 (2026-12-09~17 토큰 만료로 8일간 전부 실패).
# 맥 알림을 띄우고, 키체인에 텔레그램 값이 있으면 텔레그램으로도 보낸다. 같은 종류는 하루 한 번만.
notify() {   # notify <종류> <내용>
  local mark tok chat
  mark="$HOME/Library/Logs/lifebot-notified-$1"
  [ "$(cat "$mark" 2>/dev/null || true)" = "$(date +%F)" ] && return 0
  date +%F > "$mark" || true
  osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "life-bot 트리거"' \
    -e 'end run' "$2" >/dev/null 2>&1 || true
  tok="$(security find-generic-password -a "$USER" -s life-bot-telegram-token -w 2>/dev/null || true)"
  chat="$(security find-generic-password -a "$USER" -s life-bot-telegram-chat -w 2>/dev/null || true)"
  if [ -n "$tok" ] && [ -n "$chat" ]; then
    # 주소에 봇 토큰이 들어가므로 프로세스 목록에 안 보이게 설정을 stdin 으로 넘긴다
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$tok" \
      | curl -sS -m 20 -o /dev/null -K - --data-urlencode "chat_id=$chat" \
          --data-urlencode "text=⚠️ life-bot 트리거: $2" || true
  fi
}

TOKEN="$(security find-generic-password -a "$USER" -s "$KEYCHAIN_SERVICE" -w 2>/dev/null || true)"
if [ -z "$TOKEN" ]; then
  echo "❌ 키체인에 토큰이 없습니다. 아래 명령으로 먼저 저장하세요:" >&2
  echo "   security add-generic-password -a \"\$USER\" -s $KEYCHAIN_SERVICE -w" >&2
  notify token "키체인에 GitHub 토큰이 없어 알림이 제시간에 나가지 않습니다. set-token.sh 를 실행하세요."
  exit 1
fi

if [ -n "$SLOT" ]; then
  PAYLOAD="{\"event_type\":\"$EVENT\",\"client_payload\":{\"slot\":\"$SLOT\"}}"
else
  PAYLOAD="{\"event_type\":\"$EVENT\"}"
fi

RESP="$(mktemp)"; HDRS="$(mktemp)"
trap 'rm -f "$RESP" "$HDRS"' EXIT

# 잠에서 막 깬 맥은 네트워크가 아직 없을 수 있다. 연결 자체가 안 된 경우(6 주소 못 찾음, 7 접속 실패)만 다시 시도한다.
for TRY in 1 2 3 4; do
  RC=0
  CODE="$(curl -sS -m 30 -D "$HDRS" -o "$RESP" -w '%{http_code}' \
    -X POST "https://api.github.com/repos/$REPO/dispatches" \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer $TOKEN" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -d "$PAYLOAD")" || RC=$?
  [ "$RC" -ne 6 ] && [ "$RC" -ne 7 ] && break
  [ "$TRY" -lt 4 ] && sleep 10
done

STAMP="$(date '+%Y-%m-%d %H:%M:%S')"
if [ "$CODE" = "204" ]; then
  echo "$STAMP  ✅ $EVENT${SLOT:+ ($SLOT)} 실행 요청 완료"
  # GitHub 이 응답 헤더로 토큰 만료일을 알려준다. 2주 전부터 하루 한 번 미리 알린다.
  EXP="$(tr -d '\r' < "$HDRS" | awk 'tolower($1)=="github-authentication-token-expiration:"{print $2}')"
  EXP_TS="$(date -j -f %Y-%m-%d "$EXP" +%s 2>/dev/null || true)"
  if [ -n "$EXP_TS" ]; then
    LEFT=$(( (EXP_TS - $(date +%s)) / 86400 ))
    [ "$LEFT" -le 14 ] && notify expiry "GitHub 토큰이 ${LEFT}일 뒤($EXP) 만료됩니다. 새로 발급해 set-token.sh 를 실행하세요."
  fi
  exit 0
else
  echo "$STAMP  ❌ $EVENT${SLOT:+ ($SLOT)} 실패 — HTTP $CODE" >&2
  head -c 300 "$RESP" >&2; echo >&2
  case "$CODE" in
    401) echo "   → 토큰이 잘못됐거나 만료됐습니다. 키체인의 값을 갱신하세요." >&2 ;;
    403) echo "   → 권한 부족. 토큰에 이 레포의 Contents 쓰기 권한이 있어야 합니다." >&2 ;;
    404) echo "   → 레포를 못 찾거나 토큰에 접근 권한이 없습니다." >&2 ;;
  esac
  if [ "$CODE" = "401" ]; then
    notify token "GitHub 토큰이 만료됐거나 잘못돼 알림이 제시간에 나가지 않습니다. 새로 발급해 set-token.sh 를 실행하세요."
  else
    notify "http$CODE" "$EVENT 실행 요청 실패 (HTTP $CODE). 로그: ~/Library/Logs/lifebot-trigger.log"
  fi
  exit 1
fi
