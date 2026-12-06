---
trigger: always_on
---

# 이 저장소의 규칙 (higgack/thesis)

이 파일은 안내판일 뿐이다. 규칙 원본은 저장소 루트의 두 파일이다.
작업을 시작하기 전에 **둘 다 끝까지 읽는다.** 매 세션마다 읽는다.

1. `AGENTS.md`: 커밋·푸시 게이트, 배포 브랜치, VM 운영, 비용 기본값을 담은 최종 기준.
2. `AGENT_GUIDE.md`: 한국어 소통 규칙. §4 답변 순서는 `AGENTS.md`가 효력을 준다.

두 파일이 어긋나면 `AGENTS.md`를 따른다(예외는 `AGENTS.md`의
「Branch / push policy」에 적혀 있다).

## 매 턴 잊기 쉬운 것 (원본은 AGENTS.md)

- **커밋·푸시는 최신 사용자 메시지에 트리거 단어가 있을 때만 한다**:
  커밋 · 푸시 · 배포 · deploy · commit · push · 올려 · 내보내 · ship · release.
  트리거가 없으면 편집만 하고 디스크에 남긴다. "푸시할까요?"라고 묻지 않는다.
- 배포 브랜치는 `claude/personal-rag-knowledge-base-sLSvV`이다. 이 브랜치에는
  **force-push를 절대 하지 않는다.** GitHub Copilot과 함께 쓰는 브랜치다.
  `main`에는 이 코드가 없다.
- 푸시하기 전에 `bash scripts/preflight.sh`를 돌린다. exit 1이면 푸시하지 않는다.
- 사용자에게 `git pull`·`docker compose up`·`restart`를 하라고 하지 않는다.
  배포는 VM의 `auto_pull.sh`가 1분 안에 자동으로 한다.
- VM `.env`의 비밀값은 출력하지 않는다.
- 답변은 한국어로 한다. 확인하지 못한 것은 "미검증"이라고 적는다.
- 매 턴 끝에 상태 줄을 단다: `📦 누적: N개 파일` 또는
  `📦 worktree 누적: 0개 (현재 깨끗)`.
