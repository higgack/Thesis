#!/bin/bash
# One-off: compare study notes / wiki pages written by Gemini vs Claude,
# using the owner's Claude subscription (no API key). Read-only on data/;
# see compare_claude.py. Extra arguments go to the Python script, e.g.
#   bash compare_claude.sh --model haiku --notes 5 --wiki 0
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
OUT="$HOME/compare_out"
mkdir -p "$OUT" || exit 1

CLI="$(command -v claude || echo "$HOME/.local/bin/claude")"
CLI="$(readlink -f "$CLI" 2>/dev/null)"
if [ -z "$CLI" ] || [ ! -x "$CLI" ]; then
    echo "Claude Code가 설치돼 있지 않습니다. 먼저 설치해 주세요."
    exit 1
fi

# The stock bot on this VM already keeps the owner's subscription token
# (same account, same quota), so reuse it; never print the value.
CLAUDE_CODE_OAUTH_TOKEN="$(sed -nE \
    's/^[[:space:]]*(export[[:space:]]+)?CLAUDE_CODE_OAUTH_TOKEN[[:space:]]*=//p' \
    "$HOME/stock/.env" 2>/dev/null | tail -1 | tr -d "\"'\r")"
if [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ]; then
    echo "Stock에 저장된 구독 토큰을 사용합니다."
else
    # Typed hidden: not on screen, not in shell history.
    read -rsp "구독 로그인 토큰을 붙여넣고 Enter (화면에 안 보이는 게 정상): " CLAUDE_CODE_OAUTH_TOKEN
    echo
fi
CLAUDE_CODE_OAUTH_TOKEN="${CLAUDE_CODE_OAUTH_TOKEN//[[:space:]]/}"
case "$CLAUDE_CODE_OAUTH_TOKEN" in
    sk-ant-oat*) ;;
    sk-ant-api*) echo "이건 따로 결제되는 API 키입니다. claude setup-token 으로 만든 토큰을 넣어 주세요."; exit 1 ;;
    *) echo "토큰이 sk-ant-oat 로 시작하지 않습니다. 다시 실행해 주세요."; exit 1 ;;
esac
export CLAUDE_CODE_OAUTH_TOKEN

# Only the settings that shape the wiki prompt, never the secrets.
ENVS=()
while IFS= read -r line; do ENVS+=(-e "$line"); done < <(
    grep -E '^(OBSIDIAN_VAULT_PATH|WIKI_[A-Z_]+)=' .env 2>/dev/null |
        tr -d "\"'\r")

rm -f "$OUT/compare_claude.html"
docker run --rm -m 1500m --cpus 1 -e CLAUDE_CODE_OAUTH_TOKEN \
    ${ENVS[@]+"${ENVS[@]}"} \
    -v "$PWD/data:/app/data:ro" -v "$PWD/scripts:/s:ro" -v "$OUT:/out" \
    -v "$CLI:/usr/local/bin/claude:ro" \
    thesis-bot python -u -I /s/compare_claude.py "$@"
rc=$?
unset CLAUDE_CODE_OAUTH_TOKEN
if [ $rc -ne 0 ] || [ ! -s "$OUT/compare_claude.html" ]; then
    echo "비교를 끝내지 못했습니다. 위 메시지를 확인해 주세요."
    exit 1
fi

# The bot's network, so the local Telegram API server resolves.
docker run --rm -m 300m --network container:thesis-bot-1 --env-file .env \
    -v "$PWD/scripts:/s:ro" -v "$OUT:/out:ro" \
    thesis-bot python -I /s/compare_claude.py --send /out/compare_claude.html
echo "파일 위치: $OUT/compare_claude.html"
