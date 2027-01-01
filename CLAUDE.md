# Project notes for Claude

Canonical rules + standing facts for this project now live in
**`AGENTS.md`** (repo root) — a single source shared with GitHub Copilot
and any other AI dev agent working on this repo, so the two stop
drifting apart (consolidated 2026-08-09; previously this file and
`.github/copilot-instructions.md` covered the same ground separately).

`AGENT_GUIDE.md` is imported too (2026-09-06). It is not decorative:
`AGENTS.md` gives its §4 (답변 순서) binding authority, so a session that
never loads it is missing a rule it is expected to follow. Everywhere
else `AGENTS.md` wins — see its `## Branch / push policy`.

## 금융검증·스킬 인계 (2027-01-02)

개인 Claude의 사용량 한도로 중단된 금융 분석 요청을 사용자가 Copilot에
맡겼다. Copilot이 수동 입력 DCF·포트폴리오 위험 계산·백테스트 원장
부분 감사를 구현하고 프로젝트 스킬을 설치했다. 상세 범위·스킬 출처·주의사항은
`HANDOFF.md` 맨 위를 읽고, 실제 반영 상태는 git 이력과 VM 알림으로 확인한다.

@AGENTS.md

@AGENT_GUIDE.md
