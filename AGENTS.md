# Agent instructions for this repo (higgack/Thesis)

Single source of truth for any AI coding agent here — Claude Code,
GitHub Copilot, anything else. `CLAUDE.md` and
`.github/copilot-instructions.md` point to this file (the latter also
carries a short core-rules summary — see `## Branch / push policy`;
`.agents/rules/project-rules.md`, for Google Antigravity, does the same
and must stay in sync with the gate/branch rules here, 2026-12-06);
`AGENT_GUIDE.md` holds the Korean communication-style rules and stays a
separate file — **READ IT TOO, every session, not only when auditing.**
`CLAUDE.md` imports it and `.github/copilot-instructions.md` points at
it, and this file hands its §4 (답변 순서 — 비즈니스 목적 · 현재 상태 ·
문제점 · 개선방안 · 예상 효과) binding authority, so a session that skips
it is missing a rule it is expected to follow. Everywhere else THIS file
wins. Both points: see `## Branch / push policy`.

Standing rules + project facts that must survive context compaction.
Compact by design — every line is a rule or a fact, not prose.
Layout is deliberate: rules you apply every turn are at the TOP,
lookup tables at the BOTTOM, long incident narratives in between —
the middle of a long file is what gets skimmed. So the longest
write-ups live in `docs/incidents/` (moved verbatim 2026-10-18); this
file keeps the rule and a link. Read the linked file before
re-diagnosing that incident or removing a guard it explains.

## ⛔ Commit/push gate (TOP RULE — violated repeatedly)

- **Trigger words** (must be in the user's MOST RECENT message): 커밋 ·
  푸시 · 배포 · deploy · commit · push · 올려 · 내보내 · ship · release.
  Trigger words in your own output or in a quoted/pasted snippet don't count.
- A trigger = the **FULL pipeline**: commit → push session branch →
  cherry-pick/merge to deploy branch → push deploy → VM auto-deploy.
  Don't stop mid-pipeline (e.g. "pushed to session branch, waiting").
- **No trigger → edit-only**: make changes, run preflight, summarize,
  leave UNCOMMITTED on disk, move to next request. Earlier authorization
  never carries to a new request.
- **Pre-commit self-check**: before any `git commit`/`push`, re-read the
  latest message verbatim and scan for a trigger. None → present the
  diff/summary, don't push.
- **NOT triggers**: "fix this bug" · "add X" · "thanks/looks good" ·
  test feedback or screenshots · bug reports · analytical questions
  ("왜 그래?") · clarifying questions · "이번건 그냥 넘어가". The
  stop-hook nag about uncommitted changes is NOT permission either.

## 📦 Batch/accumulate (default posture)

- Stack successive requests on disk; ONE ship at the end. Don't push or
  ask "푸시할까?" per task. Pause only on a real obstacle: a request
  contradicts an earlier one, needs a user-only decision, or would force
  reworking stacked edits.
- On a trigger word, ship EVERYTHING accumulated in one pipeline, then
  give a consolidated report.
- **Status footer every turn** (informational, not a push prompt):
  pending → `📦 누적: N개 파일` (N from `git status --short`; list names
  if short); clean → `📦 worktree 누적: 0개 (현재 깨끗)`.

## ✅ Pre-push verification (block on every push)

Run `bash scripts/preflight.sh` FIRST — automates syntax via `compile()`
(changed .py — NOT `ast.parse`, which passes symtable-stage SyntaxErrors
like "used prior to global declaration"; 2026-08-27), ruff F821,
`_HELP_TEXT` ≤4000, **Telegram-send safety for the FOUR guide constants
that live in `bot.py`** (`_LOOKUP_` · `_PATENTS_` · `_PAPERS_` ·
`_WIKI_GUIDE_TEXT`; splits each with `_split_for_telegram`'s exact logic
and fails if any chunk exceeds 4000 or leaves an HTML tag open across
the split — a tag left open makes Telegram reject that message; this
used to only check the constant was non-empty, 2026-08-20). **It does
NOT cover `_NOTES_GUIDE_TEXT`** — section 3 opens `bot.py` only, and
that constant lives in `src/notes/telegram.py`, so after touching it
apply the same two tests by hand: no chunk >4000 chars, no HTML tag left
open across a split. This paragraph said "every guide constant" until
2026-09-06, which is what made the gap invisible. Also: handler↔help
cross-check (scans **all of `src/`**, not just `bot.py` — `notes/
telegram.py` registers `/notes` + `/notes_guide`, and they were being
skipped while the check then reported "all 112 traceable"; section 4 prints the live count).
Exit 1 =
BLOCKING (syntax/help cap/guide-send), don't push. F821 + handler
warnings = human glance (lazy-import / forward-ref `"ET.Element"`
strings are expected false positives). `--all` scans every tracked .py.
Preflight covers Python mechanics only — trace shell/cron/Telegram by hand:

- **Shell**: trace fresh-VM / idempotent re-run / race-loss. Every
  notification needs a HARD off-switch on no-op runs (every-minute script
  sends NOTHING when nothing changed). `\n` in double quotes is LITERAL —
  use `$'\n'`, printf, or a real newline. State files must be writable by
  cron user, not cleaned by git/docker, atomic write+read. `bash -n`.
- **Python**: preflight already `compile()`s every changed .py — never
  downgrade that to `ast.parse`. By hand: trace one happy + one error
  path; wrap optional-dep imports in try/except.
- **Cron**: imagine every-minute-for-24h — no spam (fix dedup first).
  List every cron entry touching the same resource; the loser sends nothing.
- **Telegram**: hand-write the message with substituted values (catch
  literal `\n`/`\t`); rate-limit anything that could fire >5×/hr.
- **Persistence**: atomic write; missing→default, corrupt→.bak; host vs
  container path differs (`/app/data` vs `~/Thesis/data`).
- **NEVER**: add a recurring cron entry (existing ones cover all cases;
  one-off pinned-date reminder OK on explicit request) · ship a script
  whose only off-switch is a `data/` state file · use `"\n"` in a bash
  double-quoted string · leave RECURRING work as "run this yourself"
  (a one-off diagnostic/repair is the opposite case — see
  Automation-first).
- When a hand-traced shell/cron/Telegram/persistence change still leaves
  you unsure it is safe → STOP and raise **the doubt itself**; don't
  push. That is not a request for push permission — the commit gate is
  detected, never solicited (`📦 Batch/accumulate` bans asking
  "푸시할까?"). Said "When in doubt → STOP, ASK before pushing" until
  2026-09-06, objectless, the same failure mode as the old "Review first".

## 🔍 완료 보고 전 검증 (verify-before-report)

"완료/배포됨/통과/확인됨" 같은 상태를 보고하기 전, 이번 세션의 실제 tool
결과와 대조한다. 근거 없이 좋게 말하지 않는다:
- 확인 못 한 항목은 "미검증"이라고 명시. 테스트/스크립트가 실패했으면
  실제 출력(에러 메시지)을 인용. 스킵한 단계는 스킵했다고 말할 것.
- 백그라운드 작업(예: `/wiki_fix_confirm`) 진행상황 보고도 동일 —
  progress_cb가 실제로 찍은 값만 보고, 추정치를 완료로 포장하지 않는다.
- 배포 완료 보고는 VM의 실제 "✅ 배포 완료 <sha>" 알림 기준 (VM ops
  섹션의 auto_pull.sh 동작과 일치해야 함), 푸시만 하고 완료라 부르지 않기.

## 🪶 Token-lean output (Ponytail lazy-first, 2026-07-10)

같은 아웃풋을 최소 토큰으로. 코드/응답 생성 전 사다리 순서로 자문 —
위 단계에서 해결되면 아래로 내려가지 않는다:
1. 안 만들어도 되나? (기존 동작·명령으로 이미 충분한지)
2. 코드베이스에 이미 있나? — grep 먼저, 재구현 금지
3. stdlib·기존 의존성으로 되나? (새 패키지 추가는 최후)
4. 한 줄/최소 diff로 되나?
5. 그제서야 최소 구현
- 부분 수정(Edit) > 통짜 파일 재생성. bot.py(~16.6k줄, 2026-12-24) 통독
  금지 — Grep/Explore(quick)로 필요한 함수만. 이 숫자는 이제
  `preflight.sh` 섹션 9가 실제 줄 수와 대조한다(문서만 낡는 걸 막으려고).
- 설명은 결론 먼저, 필요한 만큼만; 안 갈 선택지 나열 금지.
- 절약 대상 아님(non-negotiable): 검증·에러처리·보안·preflight·
  단계별 VM 안내(위 VM ops 규칙) — 여기서 줄이면 버그로 더 비쌈.

## 🧭 Claude 모델 고르기 (owner 지시 2026-11-10)

출처: claude.dev 블로그 "Which Claude model should you build with?"
(Addy Osmani, 2026-11-09). 이 저장소 봇의 LLM은 Gemini라서 이 규칙은
**에이전트(Claude Code)의 작업 방식에만** 적용되고, `## Cost defaults`는
건드리지 않는다.
- **메인 세션은 Opus 5.5 medium이 기본이다.** 코드 편집과 판단은 메인
  모델이 한다. 메인 모델과 effort는 owner가 `/model`·`/effort`로 바꾸고,
  에이전트는 바꿀 수 없다. "하이쿠/소넷/오퍼스/페이블 + low~max"를 어떻게
  적어도 같은 지정으로 읽는다.
- **서브에이전트는 작은 모델을 쓴다.** 파일 찾기, 로그·테스트 출력
  읽기, 웹 페이지 읽기·요약처럼 틀려도 바로 티가 나는 일은 Agent 호출에
  `model: haiku`를 쓰고, 조금 더 판단이 필요하면 `sonnet`을 쓴다. 기본
  Explore는 세션 모델(Opus)로 돈다. 그래서 탐색을 싸게 하려면 모델을 직접
  지정한다. 코드 수정이나 커밋 판단은 서브에이전트에 넘기지 않는다.
  owner가 모델을 지정하면 그 지정을 따른다. effort는 owner가 말했을
  때만 지정한다.
- **메인 컨텍스트는 가볍게 유지한다.** bot.py처럼 장황한 읽기는
  서브에이전트에 맡기고, 메인에는 결론만 받는다. 매 턴 다시 보내는
  컨텍스트가 비용이다.
- **모델이 부족할 때는 순서를 지킨다.** ① 자기 검증 수단(preflight,
  테스트, 재현 스크립트)이 있는지 확인한다. ② owner에게 effort를 한 단계
  올리자고 제안한다. ③ 상위 모델을 낮은 effort로 써 보자고 제안한다.
  high를 넘기기 전에는 상위 모델부터 시험한다.
- **모델은 자연스러운 경계에서 바꾼다.** 프롬프트 캐시는 모델마다 따로라
  전환 첫 턴에 전체 캐시 쓰기 비용이 든다. 그래서 `/compact` 뒤에 바꾸거나
  짧은 계획을 들고 새 세션을 연다. 하위 모델로 내려가면 이전 사고
  과정(thinking)이 버려진다.

## Standing rules

- **Read the code you're about to change, before changing it** — no
  blind edits, no patching from memory of what a function probably does.
  This is about reading, NOT about showing the user a plan first: an
  ORDINARY edit needs no permission — it only accumulates on disk. And
  you never ask for the commit either; the gate above is **detected**
  (a trigger word in the latest message), never solicited. (Was "Review
  first" until 2026-09-06, which had no object and read to a fresh agent
  as "present a plan and wait".)
  - **"Ordinary" excludes these — they need asking first even as an
    edit**: `## Cost defaults (don't change without asking)` · adding a
    write/mutate tool to the MCP server · adding Chroma to the MCP server
    (re-raise the RAM tradeoff) · dropping a LIVE command from
    `_HELP_TEXT` · starting anything under `## Backlog (not active until
    the user asks)` · anything in the irreversible bullet below. Each is
    stated in its own section; this list exists because the blanket
    sentence above sits near the top and those sections do not
    (2026-09-06 — the blanket was added that morning and silently
    outranked all of them by evening). **The list is not closed**: any
    other section that says "without asking / explicit request /
    explicit approval / re-raise" counts the same. Grep for those when
    unsure rather than reading this list as exhaustive.
- **되돌릴 수 없는 작업은 하기 전에 확인한다.** 보통의 편집은 승인이 필요
  없지만(디스크에만 쌓임) 되돌릴 수 없는 것은 다르다 — 데이터 삭제,
  `_ENT_STOP`·`_ENTITY_ALIASES` 추가(엣지 대량 삭제·병합), 위키 토픽 삭제,
  `.env` 값 변경(실행은 사용자가 하지만 코드 기본값을 이기므로, 현재 값을
  먼저 확인하고 영향에 합의한 뒤 제안한다 — 제안 자체를 허락받으라는 뜻이
  아니다). 개별 항목은 각 섹션에 자세히 있고, 이 줄은 그 목록에 없는
  새로운 경우까지 덮는 일반 원칙이다.
  - **확인은 그 줄을 쓰는 자리에서 받는다** — KG 섹션의 *"Confirm the edge
    count with the user before adding a term"* 과 같은 시점이고, 이 파일에
    다른 시점은 없다. 커밋 경계는 **마감선**이지 확인 시점이 아니다:
    미확인 편집을 스택에 남기면 트리거 하나에 「멈추지 말 것」 규칙을 타고
    그대로 배포되고, `_ENT_STOP`·`_ENTITY_ALIASES`의 파괴는 편집이 아니라
    **배포 후 부팅 스윕**에서 일어나므로 "아직 편집일 뿐"은 변명이 안 된다.
    (2026-09-06 한때 "커밋에 넣기 전"이라고 썼다가 되돌렸다 — 그건 최상단의
    「파이프라인을 멈추지 말 것」과 정면으로 부딪히는 시점이었다.)
  - **force-push는 이 목록에 없다 — "확인받으면 되는 것"이 아니라 금지다**
    (「Branch / push policy」 첫 항목). 배포 브랜치는 Copilot과 공유하므로
    남의 커밋을 지우는 데 "응 해" 한 마디는 근거가 못 된다.
    (2026-09-06 이 목록에 잘못 넣었다가 같은 날 제거.)
  (2026-09-06 추가: 이 원칙이 `AGENT_GUIDE.md`에만 있었는데 `CLAUDE.md`·
  `copilot-instructions.md` 둘 다 이 파일만 가리켜서, 이 파일만 읽는
  에이전트에겐 안전망이 통째로 안 보였다.)
- **환경·비용·"X는 안 됨" 단정엔 날짜 태그** `(YYYY-MM-DD)` 필수; 관련
  작업을 다시 만질 때마다(최소 분기 1회) 의심·재검증. 쌓이기만 하는
  negative claim은 stale해진다 — 실제로 "₩10만/mo" 비용 가정이 4배 틀린
  채 남아 있었음. wiki는 `wiki.lint()`가 stale single-source >30d를 이미
  자동 플래그(중복 구현 금지).
- **라이브러리·환경 능력 단정 전 실제 확인.** "이 라이브러리엔 그 기능이
  없다" / "로그에 그런 건 없다"고 말하기 전에 설치된 버전의 문서·타입·
  소스를 직접 읽는다. **grep이 빈 결과를 내면 먼저 패턴을 의심할 것** —
  코드가 실제로 찍는 문자열을 읽고 다시 검색한다 (2026-08-21에
  `unsupported url` / `미지원`으로 세 번 헛짚었는데, 실제 로그는
  `unsupported 0`이었고 한글 문구는 로그가 아니라 텔레그램 메시지였다).
  직접 구현하거나 패키지를 추가하기 전에 이미 설치된 의존성부터 확인.
- **사용자가 보는 층에서 확인하고 보고한다.** 서버·DB·파일이 맞는 것과
  화면이 맞는 것은 다르다. 2026-08-27 하루에 두 번 같은 실패를 했다 —
  mermaid 복구 후 md 는 깨끗한데 페이지는 옛것(증분 캐시가 md 변경을
  안 봄), 종류 배지 변경 후 DB·서빙 HTML 둘 다 맞는데 브라우저가
  304 캐시본. 둘 다 "고쳤다"고 보고했다가 사용자가 반증했다. 수정 전에
  증상을 먼저 재현하고, 수정 후 **같은 방법으로** 다시 확인할 것.
- **LLM 프롬프트는 규칙을 더할수록 나빠질 수 있다.** 노트 치트시트에
  정렬·표 형식·셀 길이 규칙을 붙였더니, 모델이 조건을 만족시키는 대신
  섹션을 통째로 "해당 없음"으로 비웠다(2026-08-27, 사용자 요청으로 즉시
  원복). 프롬프트 품질은 규칙을 조이는 것보다 좋은 예시 하나가 안전하고,
  규칙을 넣었으면 다음 산출물을 반드시 눈으로 확인한다.
- **커밋 제목은 50자 이하**(하드 한계 72), 명령형("Fix X", "Fixed/Adds"
  아님), 끝에 마침표 없음. 검사: "If applied, this commit will <제목>"이
  자연스러우면 통과. 본문은 지금처럼 무엇을·왜(어떻게는 코드가 설명).
  2026-08-27 측정: 최근 40개 중 50자 이하가 1개뿐이라 `git log --oneline`
  이 읽히지 않는다.
- **폴백·호환 경로는 지우지 않는다.** 평소 안 타는 코드 대부분이 실패
  경로다: `.bak` 로드 폴백, `_triaged_pdf_extract`→전체 로더 폴백("never
  makes ingest worse"), LLM 재작성 50% 손실 가드, 리랭커 폴백,
  `content_hash=NULL` 레거시 처리, `WIKI_BATCH_HOUR` back-compat, KG 부팅
  스윕(early exit 금지). "쓰이지 않는 코드"로 보여도 삭제 전에 어떤 사고가
  이걸 만들었는지 먼저 찾을 것. 신규 프로젝트용 "하위 호환 버리고 단순화"
  조언은 사고 이력이 쌓인 이 운영 시스템엔 그대로 적용되지 않는다.
- Every ingest-pipeline change applies to new ingest AND the retry queue
  — never partial.
- **📋 Commands page = `_LOOKUP_GUIDE_TEXT`.** A section needs the
  `═══` line above AND below its `<b>title</b>`: 16–19 (Alpha, IR, 텐배거,
  나침반) lacked them until 2027-01-01 and sat unseen inside 15. Each
  section says 목적 · 비용 · 사용법; cost badges are `_COST_HINTS`
  (`regenerate.py`).
- **Lists that grow fold 연도 → 월 → 일** (owner 2027-01-01):
  `widgets.YEAR_FOLD` wraps the month groups in the browser; a new list page
  adds it. Stock has its own copy (`bot/year_fold.py`).
- Update `_HELP_TEXT` (`src/bot.py`) whenever the user's EXPERIENCE
  changes: command added/renamed/removed, policy, model id, cost
  structure, or visible behaviour. Pure internal refactoring is exempt.
  Keep ≤4000 chars (single Telegram message). This is the same trigger
  as the guide-constants rule below — they were worded differently
  ("policy change" vs "command/feature/policy change") until 2026-09-06,
  which left internal-behaviour changes undecided. **Tie-breaker for the
  middle cases** (`LOCAL_RERANKER_ENABLED=0` made search faster;
  `INGEST_SEM_CAPACITY` 4→3 changed throughput; a runaway retry doubles a
  note's cost): update it. A line of help costs nothing; a behaviour the
  user can feel but can't find documented costs a support round-trip.
- **Never drop a LIVE command from the `_HELP_TEXT` listing.** (Removing
  the entry for a command you just deleted is the sync the rule above
  requires, not a violation of this one.) Tight on space →
  condense the prose sections first (핵심·트리거·모델·Retry·문제해결·백엔드;
  info-only prose was already purged 2026-07-02 — help is commands+URLs+운영
  info now); touch command listings only as a last resort + with explicit
  approval.
- `_HELP_TEXT` model ids must match `src/config.py`/`.env`; update them in
  the same commit as any model upgrade.
- **Help + ALL guide constants move together** on the same trigger as
  `_HELP_TEXT` above (user-visible change; internal refactoring exempt):
  `_HELP_TEXT` (≤4000) · `_LOOKUP_GUIDE_TEXT` (`/guide_lookup`, all
  commands) · `_PATENTS_GUIDE_TEXT` · `_PAPERS_GUIDE_TEXT` ·
  `_WIKI_GUIDE_TEXT` · `_NOTES_GUIDE_TEXT` (`src/notes/telegram.py`,
  `/notes_guide` — the only one `preflight.sh` section 3 does NOT check,
  because it opens `bot.py` only; until that changes, apply section 3's
  own two tests by hand: split it with `_split_for_telegram` and confirm
  no chunk >4000 chars and no HTML tag left open across a split).
  Patent change→patents guide, paper→papers, wiki→wiki, note→notes
  (all if it spans multiple).
- `.env` (VM) holds secrets (bot token, Google key, GitHub PAT, dashboard
  creds). Never echo it; if the user pastes it, warn + recommend rotation.
- **Dashboard ⇄ Telegram parity (user request, 2026-06-24):** a new
  *user-facing knowledge/lookup feature* (search, notes, wiki, KG — things
  you *view/query*) must be surfaced on BOTH Telegram and the dashboard,
  not Telegram-only. Wire a dashboard render + nav link in the same change.
  Pure ops/admin commands (`/failed`, `/queue`, ack flows, etc.) are
  Telegram-only — no dashboard view needed.

## Dashboard design tokens (`DESIGN.md`, 2026-09-12)

Colours live in ONE place: `widgets.DESIGN_TOKENS_CSS` (`--important`,
`--memo`, `--due`, `--danger`, `--accent`, `--tool-*`, surfaces, text).
**`DESIGN.md` at the repo root is the agent-readable copy of it** plus the
meaning of each token and the note-row state colours — read it before
touching any `src/dashboard/*_render.py` CSS. Format borrowed from
`google-labs-code/design.md` (alpha); their npm CLI is deliberately NOT a
dependency — this is a Python repo and `preflight.sh` section 7 does the
two checks worth having in stdlib.

- **Never invent a colour.** Use `var(--token)`. Pulling one out of
  Tailwind/GitHub/Material is how this codebase ended up with three
  greens (`#2faf6a` `#10b981` `#2da44e`) and two oranges (`#f5a623`
  `#f59e0b`). `git blame` on the 24 lines carrying the two most-repeated
  of those (`#10b981` ×16, `#f59e0b` ×16) attributes every one to Claude
  — zero to Copilot — so this is a rule about YOUR behaviour, not
  someone else's.
- **`widgets.py` and `DESIGN.md` change in the SAME commit.** Section 7
  compares every token value in both directions and warns on drift; a
  design doc nobody verifies is worse than none.
- **Section 7 is a RATCHET, not a rule.** Today's debt is recorded as
  baselines in the script (retyped-literal count, distinct off-palette
  colours, the WCAG-failing selector list) and only an INCREASE warns, so
  a clean run stays clean. Fix some debt → lower the baseline in the same
  commit. Don't convert it into an unconditional 100-finding report: that
  is the "notification with no off-switch" this file bans.
- **The colour debt is NOT to be bulk-fixed unasked.** 21 rules are below
  WCAG AA and ~89 off-palette colours remain; changing them changes what
  the user sees, so it needs their eyes (owner's call, 2026-09-12: "A+B,
  C는 나중에"). `wiki_render`/`universe_render` keep their own palettes on
  purpose — folding them in is a design change, not a de-duplication.

## (F-2) 실적 데이터 — 프롬프트가 아니라 출력을 검사한다 (2026-09-13)

회사 분석 답변의 마지막 섹션(`agent.py`의 (F-2)). 규칙은 이미 다 적혀
있는데 모델이 안 지킨 사고가 반복됐다 — 케이씨텍 답변에서 연간 매출
차트가 통째로 빠지고, 차트에만 있는 F.2027이 표엔 행조차 없었다.
**규칙을 또 조이지 말 것** (「LLM 프롬프트는 규칙을 더할수록 나빠질 수
있다」). 두 갈래로 대응한다:

- **출력 검사·수리** — `bot._audit_f2_structure` (무료, 모든 답변):
  짝 잃은 매출/OP 차트를 표 숫자로 재구성 · 차트에만 있는 기간을 표
  행으로 복원 · 연간 ⇄ 분기 숫자 모순 경고. 숫자를 지어내지 않는다 —
  전부 그 답변이 이미 출력한 값이고, 보강한 것에는 꼬리표를 붙인다.
  `_audit_f2_numbers`(매출==OP, OP>매출, 마진>70%)와 짝이다.
- **예시를 고친다** — 프롬프트의 예시 표/차트 숫자 자체가 서로 안 맞았다
  (2026 분기 OP 합 64조 vs 연간 30조). 모델은 규칙보다 예시를 따라한다.
  2026-09-13에 연간 ⇄ 분기 ⇄ 차트가 모두 맞도록 다시 짰고, **예시가
  자기 검사를 통과하는지 확인하는 것이 회귀 테스트다**
  (`_audit_f2_structure`에 예시 표를 그대로 넣어 경고 0 확인).

- **연간⇄분기 대조의 임계는 "배수 2" 하나뿐이고, 이유가 있다.** 남은
  분기 평균이 직전 분기의 절반 미만이거나 두 배 초과일 때만 운다. 더
  좁히면 계절성을 오탐한다. **아는 분기가 1Q부터 연속일 때만** 적용 —
  3Q·4Q만 아는 경우 "남은 분기"는 더 이른 분기라서, 하반기 집중 램프를
  오류로 잡는다 (프롬프트의 웹 자료 예시가 정확히 그 모양이었다).
  분기 합이 연간을 이미 초과하는 경우는 임계 없이 항상 경고 — 산술적
  모순이라 오탐이 불가능하다.
- `_send_agent_reply`의 핫 패스라 `try/except`로 감싸 두었다. 수리가
  실패하면 모델 원본 그대로 나간다 — 이 폴백을 지우지 말 것.

## VM ops — always step-by-step

Any command the user must run manually MUST include: (1) exact
copy-paste command, no placeholders; (2) for editors (nano/vim/less)
every keystroke — cursor move, delete, save, quit, intermediate prompts;
(3) expected output (say so if silent on success); (4) failure recovery
(bad output + how to back out); (5) verification command + its correct
output. Never "open editor and remove the line" / "save and exit" /
"should work now".

- **The VM host clock is KST; the containers and every log stamp are UTC.**
  `docker logs --since/--until` reads a time without a zone as HOST local
  time, so `--since 2026-12-08T04:26:30` returned 12-07 19:26 UTC logs
  (2026-12-08). Always write the `Z`: `--since 2026-12-08T04:26:30Z`.

## Automation-first

"from now on / 매번 / 항상 / 자동으로 / 알아서" → APScheduler hook (this
bot's own scheduler — the default choice) · docker compose service · git
hook/Action · an EXISTING cron entry, extended. **Not a new RECURRING
cron entry** — the NEVER list above forbids that and the existing
crontab already covers every case; this line used to read "→ cron · …"
first, prescribing the remedy the same file bans (fixed 2026-09-06).
A **one-off pinned-date** cron entry on explicit request is still fine
and always was — the crontab has one (the EPO reminder). Don't read
this line as refusing "2026-10-15에 한 번만 알림 걸어줘".
Never leave RECURRING work as "run it yourself". Check existing
`crontab -l` + `docker-compose.yml` first. If the user must do anything
to keep it running, that's a bug.

**A ONE-OFF is the opposite case** — a diagnostic, a data repair, a
migration that runs once: hand the user the command, in the「VM ops」
format above. Automating a one-off is the bug there. Read literally,
this line and the NEVER list above banned every manual command while
the VM ops section directly above specifies how to write one, so an
agent following the letter would add a cron entry or a whole new
command rather than hand over a `docker exec` one-liner (corrected
2026-09-06 — the DCF-note diagnosis, repair and question-restore all
ran on such one-liners). This does NOT reopen the deploy trio: `git
pull` / `compose up` / `restart` stay banned as a way to make the bot
pick up new code — that is `auto_pull.sh`'s job, and a stalled deploy is
not a "one-off repair" because it already retries and the watchdogs
already restart. The compose commands this file itself prescribes are
NOT that, and stay allowed: `up -d --force-recreate <svc>` after a
`.env` edit, and the OCR backend's documented
`--profile ocr-local up -d ocr-worker` / `stop ocr-worker` switch. `git
pull` has no such case — never hand it over. (Until 2026-09-06 this said
the `.env` force-recreate was "the only exception", which the OCR
section already falsified.)

## Branch / push policy

Deploy branch: `claude/personal-rag-knowledge-base-sLSvV`. Work commits
go here; never push to a different branch without explicit permission.

**A fresh container starts on `main`, which does NOT hold this codebase.**
`main` shares only the root commit `5ee24ec` with the deploy branch — no
`src/`, just an unrelated "Honey model evaluation" stub whose rules are
not this project's. THIS file cannot warn the session that most needs
warning (it is not there to be read), so `main` carries its own copy of
the warning since `c8949e9` (2026-09-18): `CLAUDE.md` · `AGENTS.md` ·
`.github/copilot-instructions.md` · `README.md`, all four saying only
this. Keep them in sync with this paragraph. Check the branch FIRST, before
reading anything: `git log --oneline -1` not showing the deploy branch's
tip → `git fetch origin claude/personal-rag-knowledge-base-sLSvV` then
`git checkout -B <session branch> origin/claude/personal-rag-knowledge-base-sLSvV`
(force-push ban below is deploy-branch-only; re-basing a session branch is
fine). Hit 2026-09-18: a session read `main`'s stub for a whole turn.

**Repo is SHARED with another AI agent (GitHub Copilot, user's work
account `Noah_Lee@amat.com`) on this SAME deploy branch** — confirmed
by user 2026-07-29 ("지켜봐, 나중엔 그쪽으로 넘어갈 것" — expect
ongoing/increasing Copilot commits here; don't intervene unless asked).
- **`.github/copilot-instructions.md` carries a core-rules summary (2026-10-18)
  — keep it in sync with the Commit/push gate + Pre-push sections.**
  Copilot *code review* reads only the first 4,000 characters of an
  instruction file ([GitHub Docs](https://docs.github.com/en/copilot/how-tos/copilot-on-github/use-copilot-agents/copilot-code-review));
  the old pointer-only file therefore showed the reviewer none of the
  rules. Chat and the cloud agent are not limited that way. Keep the
  whole file under ~3,800 chars.
- **force-push to the deploy branch is forbidden, unconditionally.** Not
  "confirm then proceed", and not something a passing 응/해 authorises —
  if you think history must be rewritten, stop and explain why instead of
  asking for a yes. Until 2026-09-06 the only force-push text in this
  repo was the tail of the diverged-branch case below, i.e. a rule that
  only existed inside an `if`; that is how a top-of-file bullet could
  briefly list force-push among things you may do once confirmed, and how
  two other files came to cite an "absolute rule" that was not written
  anywhere. It is written here now.
- Before pushing to the deploy branch: `git fetch` then try `git merge
  --ff-only`. If that fails the branch diverged (Copilot pushed) —
  never force-push or discard those commits. Inspect with `git log` /
  `git diff`, dry-run with `git merge-tree <base> <ours> <theirs>` to
  check for real conflicts, then `git merge --no-ff` (ask the user
  first if anything looks contentious). Already happened repeatedly
  cleanly (first: 2026-07-29, commit 9821a7b) — same drill each time.
- `CLAUDE.md` and `.github/copilot-instructions.md` used to be two
  separately-maintained files covering the same rules and had drifted
  apart; user declined to reconcile them on 2026-07-29. Revisited and
  **consolidated 2026-08-09** (user request, after reviewing CodeWhale's
  single-`AGENTS.md` pattern): this file (`AGENTS.md`) is now the one
  canonical source, and both of those files are thin pointers to it.
  `AGENT_GUIDE.md` was left out of that merge as "different subject
  matter, no factual overlap" — which was WRONG, and went unexamined for
  six weeks (1 commit, against this file's 21). Its §5 demanded approval
  before every file edit, contradicting the batch posture above and
  making the user approve twice for one change; §3–4 mandate a
  five-section answer template, contradicting Token-lean output. §5 was
  corrected 2026-09-06. The §3–4 TEXT was left alone at the user's
  request, but only §4 keeps authority — §3 is overridden here, see the
  bullets. The file still owns communication style, and on 승인·완료 rules
  THIS file wins — with the 출력 split spelled out, because "출력" covers
  two different things and collapsing them nullifies the preference the
  user chose to keep:
  - **§4 (답변 순서) is the exception — AGENT_GUIDE wins.** It says
    "기본으로 사용합니다", a default rather than "항상", so Token-lean's
    결론 먼저 still governs length and the ordering inside each section.
    When it applies: a **proposal or an explanation** of a change. When
    it does not: status reports, a command you are handing over, a
    one-line factual answer, a diff summary. Without that split two
    agents diverge — one puts five headings on a yes/no answer.
  - **§3's "사용자가 코드를 요청한 경우에만 코드를 제시합니다" gets NO
    such exception — this file wins.** VM ops commands, a failing
    script's actual output, and the diff you are reporting get shown
    whether or not code was asked for; verify-before-report and
    「VM ops」 require it. (Do not read "the diff you are reporting" as
    an approval request — you report the diff, you do not ask to edit.)

  Audit the two together — that sentence about "no overlap" is exactly
  what kept anyone from looking.

## Auto-deploy is ACTIVE — never suggest manual git pull

VM crontab: `auto_pull.sh` every min · `@reboot` http.server 8080 ·
`scheduler_watchdog.sh` */5 · one pinned EPO reminder. `auto_pull.sh` is
the all-in-one deploy (legacy `auto_deploy.sh` consolidated in — do NOT
re-add; running both races and drops 배포 시작/완료 notices). Every min:
fetch branch → `LOCAL==REMOTE` silent exit → else send "🚀 배포 시작" →
`git pull --ff-only` + `docker compose --profile local-api up -d --build
--remove-orphans` (force-remove + retry once on failure) → inspect
`thesis-bot-1`: running → "✅ 배포 완료 <sha>", else "❌ …" + logs.
A build still running at 10 min (`BUILD_SLOW_SEC`) sends ONE "⏳ 빌드
진행 중" — a notice, never a kill: the build has no timeout on purpose
(2026-11-08 one took 51 min while healthy, and `flock` silenced every
later minute meanwhile). Don't add `timeout` to `compose_up` — it can't
reach the buildx child that keeps holding the lock.

- **A failed BUILD is retried, a failed pull is not the only latch**
  (2026-12-20): the build-failure path `docker rm -f`s the bot before its
  second attempt, and a pull that succeeded leaves LOCAL==REMOTE — so a
  build that died (disk full, 7ee54ee) left the bot DOWN with nothing
  retrying until the next push. Now `BUILD_FAIL_LATCH` holds that sha and
  `retry_failed_build` rebuilds it every 30 min (first failed retry
  announced, later ones silent), and `free_disk_hard` (all build cache,
  at ≥80% after the gentle prune) runs before each second attempt.
- **`scheduler_watchdog.sh` is NOT this project** (it monitors an unrelated
  legacy host-process system) — don't touch it or assume it covers
  `thesis-bot-1`.
- `auto_pull.sh` is also this project's own watchdog on no-deploy minutes:
  `check_heartbeat()` **auto-restarts** when `data/bot_heartbeat` is stale
  >10 min (30-min cooldown); `check_cpu_overload()` **auto-restarts**
  (`docker compose up -d --force-recreate bot`) when CPU ≥90% for ~5
  consecutive minutes. Both use a container-uptime warm-up guard and the
  deploy-window mute (`DEPLOY_STAMP_FILE`), so a build/boot spike never
  triggers a restart. A "heartbeat stale → auto-restarting" or "CPU ≥90%
  → auto-restarting" Telegram pair is these checks.
- **The CPU check reads a 1-minute AVERAGE from the container's cgroup**
  (`container_cpu_usec`, 2026-12-08), not `docker stats`' ~1s snapshot,
  which stays only as the fallback when the cgroup is unreadable. The
  snapshot is taken at the same second of every minute, so a periodic job
  that happened to straddle it read "100%" five times running: the
  dashboard refresh (:57 → :03, 6–7s) force-restarted a healthy bot at
  20:03 KST. Don't go back to a point sample for this check.
  Since 2026-12-31 it counts the bot PROCESS only (`bot_cpu_usec`), because
  the page/PDF children below may use a core for minutes while the bot
  answers normally. The container total is only the fallback.
- **Universe and KG pages have a rebuild floor** (2026-12-23):
  `UNIVERSE_MIN_GAP_SEC` 3600 (600 until 2026-12-26, owner) / `KG_PAGE_MIN_GAP_SEC` 120. meta.db/kg.db
  counts are in their signatures, so during ingest they rebuilt almost
  every 15s tick (Universe `_build_payload` 9–13s of CPU in the bot). A
  KG ★/memo edit (marks.db) still renders at once. Don't drop the floor.
- `regenerate()` skips the archive index and commands page when their
  inputs are unchanged (`_INDEX_SIG` / `_CMD_SIG`; the footer time is left out since 2026-12-26
  and means "last changed" — don't put the minute back),
  and logs per-stage timings every 5 min when a run took ≥2s
  ("dashboard regenerate: … avg per stage: …") — read that before
  guessing which render is slow.
- **All-time cost totals are running sums** (`cost._AT`, 2026-12-08):
  `all_time_krw()` was a full GROUP BY over cost.db's 1.04M rows (3.75s)
  and the dashboard ran it 3× per 15s tick (wiki 6s + reads 3–4s per tick).
  `all_time_krw` / `total_krw` / `purpose_today_month`'s 누적 now add only
  rows past the last rowid seen; `_since` (today / month-to-date /
  period, 2026-12-23) keeps the same kind of running sums per window start. That is exact ONLY because `calls` is
  append-only — never add an UPDATE or DELETE on it without resetting `_AT`.
- **NEVER run `_run_memory_cleanup()` ungated.** `gc.collect()` holds the
  GIL for the whole traversal (~100ms per million tracked objects) and
  `malloc_trim(0)` walks the whole arena. Gate it on
  `_MEM_CLEANUP_THRESHOLD` (0.90); moving it to a thread is NOT the fix,
  since the GIL is held wherever it runs.
- **`_write_heartbeat` runs ON the loop deliberately**, so a stale heartbeat
  always means something blocked the loop thread — look for sync work on
  the loop (per-tick sync SQLite is the usual culprit), not a slow worker.
- **`meta.py`'s `_W_LOCK` must never be taken on the loop**: every
  function that opens `_wconn()` runs via `asyncio.to_thread`.
  `preflight.sh` section 6 enforces it (BLOCKING) and reads the writer list
  out of `meta.py`, so a new `_wconn()` function is covered automatically.
- **Vision-OCR concurrency is capped process-wide** (`ocr_client.py`
  `_GLOBAL_OCR_SEM`, default 6). Don't remove it without re-testing
  concurrent large-PDF ingest.
- Incident write-ups behind these rules (dates, measurements, root causes):
  `docs/incidents/auto-deploy-watchdogs.md`.
- After any push, VM redeploys in 60s + Telegram alert. Correct closing
  line: "푸시 완료 (sha). 1분 내 자동 배포 + 텔레그램 알림 갈 거야."
- Never tell the user to `git pull` / `compose up` / `restart`.
- Never add cron (except one-off pinned-date on explicit request).
- Manual exceptions — this list is the complete one, keep it in sync with
  Automation-first's one-off paragraph: after a `.env` edit → `docker
  compose up -d --force-recreate <svc>` (restart doesn't re-read
  env_file) · the OCR backend switch this file prescribes, `docker
  compose --profile ocr-local up -d ocr-worker` / `docker compose stop
  ocr-worker` (see `## OCR backend`) · `docker logs` for diagnostics
  (read-only, fine to suggest) · one-off `docker exec` diagnostics and
  data repairs. **`git pull` has no exception** — that is `auto_pull.sh`'s
  job. (The OCR commands were missing here until 2026-09-06 while the
  section above already allowed them.)

## 씹힘(swallowed commands) = GIL 기아지 루프 블록이 아니다 (2026-09-16)

(Condensed 2026-10-18. Full investigation, measurements and the dated
timeline: `docs/incidents/gil-starvation-and-wconn-lock.md` — read it
before re-diagnosing a stall.)

- **Symptom ≠ heartbeat.** Swallowed commands with CPU <90% and a fresh
  heartbeat mean the loop is *starved of the GIL*, not blocked, so neither
  watchdog fires. The 「stale heartbeat = sync work on the loop」 rule
  (Auto-deploy section) still holds but is a different symptom. **Read the
  stack dump (`data/loop_stalls.log`) first.**
- **The GIL holders are CPU work, not I/O**: PyMuPDF table extraction,
  tiktoken `encode`, sqlite `fetchall()` / KG `dict(r)` conversion,
  `fts_upsert`'s `executemany`. `_widen_thread_pool`'s "I/O-bound" premise
  is wrong, but **do not shrink the pool below 24** — the 2026-08-28
  incident (commands queued behind ingest) is why it was widened.
- `sys.setswitchinterval` 5ms→1ms (`GIL_SWITCH_INTERVAL`) is a mitigation,
  not a cure (one MuPDF call still holds the GIL whole). To undo it,
  re-measure on that machine first.
- The dashboard `regenerate()` is a repeat offender. `title_url_map` is
  gated on `meta.documents_signature()` (row count + latest `ingested_at`)
  — **row count alone is wrong**: a re-ingest changes URLs, not the count.
- Detection: `STALL_DUMP_AFTER_SEC`=10, `STALL_POLL_SEC`=3 (Telegram gives
  up at its 15s connect timeout, so 10–25s stalls lose answers). Keep the
  5-minute dump cooldown.
- **The big cause was a `meta.py` `_W_LOCK` convoy**: `chunk_fts`'s
  `cid UNINDEXED` has no index, so `WHERE cid=?` full-scans; `fts_upsert`
  ran it per chunk under the global lock. Fixed with `chunk_fts_map(cid
  PRIMARY KEY, rid, doc_id)` and rowid deletes. **Any NEW write path into
  `chunk_fts` must also write the map**, or those rows can never be
  deleted. The backfill runs once in `init()` when `n_fts > n_map` (10.6s
  live, 2026-09-17).
- **Never `COUNT(*)` the `chunk_fts` FTS5 table** (2026-12-07): it reads
  the whole index — 171s on the live 1.05M rows. `meta.init()` and
  `fts_backfill` each did it at every boot, saturating the disk; the
  dashboard's per-minute Chroma `count()` (Rust, holds the GIL) then
  slowed with it and froze the bot 13–62s (8 of 9 stall dumps on
  12-06/07). Count `chunk_fts_map` instead; init compares newest FTS
  rowid vs `MAX(rid)`; the dashboard counts `chunk_fts_map` (2026-12-08;
  `vector.chunk_count_cached()` only as the FTS5-missing fallback).
- **Chroma 1.5.9's `add`/`upsert`/`update`/`delete`/`count` hold the GIL
  for the whole call** (`rust/python_bindings/src/bindings.rs`: `block_on`
  without `allow_threads`; only `get`/`query` release it). So a slow one
  freezes the WHOLE bot, stall dumper included — a dump reading `silent
  57s` while polling every 3s means the dumper itself was frozen. Inside
  `add`, every `sync_threshold` items Chroma rewrites the whole HNSW index
  (6.7GB, 2026-12-08: frozen 13:27:33–13:28:30 KST, file mtimes in that
  window). `vector.py` raises it 1000→10000 at import (`CHROMA_SYNC_THRESHOLD`)
  — 10× rarer, not shorter; unsaved items replay from Chroma's log on open.
  It must run before the first Chroma call, or the loaded segment keeps
  the old value until restart. The real fix is Chroma in its own process
  (not done; RAM split + deploy changes — ask the owner).
- **INFO logs from module import time never reach `docker logs`**:
  `bot.py` imports `store.vector` (line ~35) before `logging.basicConfig`
  (~42), so only WARNING+ survives (Python's last-resort handler). Don't
  verify an import-time change by grepping its INFO line — 2026-12-08 the
  sync_threshold line was absent although the change had applied. Read the
  state instead (here: `schema_str` in `chroma.sqlite3`, opened `mode=ro`).
- `ocr_cache_put` is a *victim* of that lock (queueing for one row), not
  the cause — don't batch it first.
- **Measure by hour, split at the deploy boundary** — not by day, and never
  a cumulative `grep -c` (a 22-day total once passed for "10 stalls").
- **Web page parsing and PDF text/table extraction run in child processes**
  (`src/ingest/heavy.py`, 2026-12-31). A burst of ~35 links froze the loop
  10-13s several times and the CPU watchdog restarted the bot twice that
  day; the dumps named trafilatura and `find_tables()`. New CPU-heavy
  parsing in the ingest path = one more name in `heavy._JOBS`, called with
  `heavy.run`, not `to_thread`. A child that crashed or timed out is never
  re-run inside the bot (a file that segfaults PyMuPDF would take it down).
  Don't switch to `multiprocessing`: spawn imports `src.bot` in the child.
- **Every in-process `find_tables()` caller goes through `loaders._PDF_EXTRACT_SEM`**
  — `notes/triage.py` didn't, so a note PDF ran a third one beside two
  ingest PDFs (11s stalls ×2, 2026-12-07 14:14). Fixed per page. A new
  PyMuPDF/HWP parsing path must take the same semaphore.
- Before that move the remaining stalls were PyMuPDF table extraction. Dropping
  `PDF_EXTRACT_CONCURRENCY` 2→1 trades PDF ingest speed for fewer stalls:
  **agree it with the user first**, and it is a `.env` value, so a code
  edit alone changes nothing.
- Lessons: do not fix before seeing live output (two wrong guesses cost
  a day); do not scale a measurement from a different-sized environment
  linearly — if measuring takes 10 seconds, measure, then design.

## Stuck ingest slots → auto-recover (don't revert to alert-only)

`_check_stuck_ingests` (`bot.py`, 10-min tick) escalates now, it does
not just alert. Both thresholds are DERIVED from
`_INGEST_TIMEOUT_SEC` — don't hardcode minutes here again. Slot older
than `_STUCK_INGEST_ALERT_SEC` (= 2 ×, so 50 min at today's 1500s) →
Telegram alert; still stuck at `_STUCK_INGEST_RECOVER_SEC` (= 4 ×, 100
min) **or every slot occupied by stuck jobs** → auto-recovery: stuck
items + the retry queue go to
`/failed` with their retry payloads (🔁 replay intact), orphan-scan
suppress marker set, `os._exit(0)` → Docker restarts.

- **Why the per-message `wait_for` can't be relied on**: it is a LOOP
  timer. A blocked/GIL-starved event loop (the recurring heavy-ingest
  pattern) never fires it, so the slot is held forever and at full
  capacity (3/3 today) ingest dies silently. Cancellation can't fix it
  either — a thread wedged in
  native code inside `to_thread`/`_CHROMA_LOCK` ignores cancel, which
  is exactly why `/queue_panic` exists and why recovery = restart.
- It was deliberately alert-only until 2026-08-20 ("first occurrence
  should be diagnosed, not masked"). That occurrence happened — 34 min
  at stage `(미기록)`, 4/4 held, ingest fully stopped — so the
  diagnose-first phase is over. Don't downgrade it back.
- `_register_ingest` stores `retry_payload` for this; a slot
  force-released without one is a silent data drop.

## Actionable alerts → ack-button pattern

Deliberate-action alerts (paddle release, ban lifted, cost over budget…)
route through `_send_actionable_alert` (`src/bot.py`): records in
`src/store/notify_acks.py` (atomic JSON), sends `[✅ 확인 / 알람 정지]`
button, hourly `_resend_unacked_alerts` re-fires every 24h until tapped,
`on_ack_callback` (`^ack:`) flips + edits to "→ ✅ 확인됨, 알람 중단".
Stable `notify_id` (e.g. `paddle_v3.4.0`, NO timestamps); dup ids refused
so recurring checks don't spam. Never raw `ctx.bot.send_message`; never
skip the hourly job.

## Resume-safety invariants

- **A live-ingest TIMEOUT drops its retry-queue copies** (`_LIVE_INFLIGHT`,
  2026-12-23). `wait_for` cancels the work, `CancelledError` skips every
  `_finish_inflight`, so the items used to re-run ~2 min later (paying
  OCR/LLM again) while also sitting in /failed. The /failed entry with its
  🔁 payload is the outcome of a timeout. A kill/restart is unchanged —
  the items still resume from the queue.
- **An `empty`/`error` result carries `retry_payload`** on every path (doc
  branch + retry drain, 2026-12-23). Without it the /failed row had no file
  name, `_scan_orphan_files` didn't know the file, and it re-queued it hourly.
- Backup (`store/backup.py`) covers `data/notes/*.md` (note BODIES — missing
  until 2026-12-23), `alpha/signals.db`, `alpha/ir_events.csv`. A new
  persistent file under `data/` must be added there.

- **The retry queue is written by a background thread** (2026-12-23,
  `_persist_retry_queue` → `retry-queue-writer`): the caller only takes a
  shallow snapshot; bursts coalesce; a sequence number keeps an older
  snapshot from overwriting a newer one. **Any path that ends the process
  must call `_flush_retry_queue()` first** — `os._exit` skips the atexit
  flush (both existing `_exit` sites do).
- **/failed keeps 200 rows but no longer deletes the excess** (2026-12-23):
  `_trim_failed` moves it to `data/failed_overflow.json` (cap 3000) and
  `_refill_failed` brings it back as rows are handled. `/failed_clear`
  ignores only what was shown. Checks that must see every parked item
  (orphan scan, raw-file prune, repeat-URL) read `_failed_all()`.
- **Approved pending-Pro questions are persisted** (`pending_pro_run.json`);
  a popped one counts as started (not re-run after a restart).

All state files use `_atomic_write_json` (tmp→fsync→rename) + `.bak` load
fallback. Live ingest entry points call `_enqueue_with_inflight` before
the pipeline and `_finish_inflight(done/retry)` after (mid-kill
recoverable). `docker-compose.yml` `stop_grace_period: 120s`. Any sqlite
`_conn()` helper must be a real `@contextmanager` that both commits AND
closes — a plain `sqlite3.Connection`'s own context manager only commits,
never closes (`notes/store.py` leaked one per call this way until fixed
2026-08-09; `kg.py`'s `_conn()` is the reference pattern to copy).
- `documents.title_norm` (`meta.py`, added 2026-08-09) is a precomputed/
  indexed copy of `_normalize_title(title)` that `find_by_normalized_title()`
  dedup-lookup relies on instead of pulling up to 5000 rows and
  normalising each in Python. Any code path that writes `documents.title`
  outside `upsert_doc()`/`update_title()` (both already keep it in sync)
  must set `title_norm` in the same statement or dedup silently goes
  stale for that row — `init()` only backfills NULL rows (i.e. ones that
  predate the column), not ones a raw UPDATE just made incorrect.

- **Boot-time `run_once` jobs need `job_kwargs=_RUN_LATE`** (`bot.py`,
  2026-12-07). `when` counts from registration, but the scheduler starts
  after the slow boot (14 min that day); APScheduler's default 1s
  misfire grace then drops the job with only a WARNING ("was missed by").
  `wiki_link_fix_once` (90s) and `wiki_drain_resume` (30s) silently never
  ran. Any new one-off boot job must pass it — including ones outside
  `bot.py` (`notes/telegram.py`'s `notes_mode_queue_resume` was missed
  the same way and fixed a deploy later).

## Disk retention policies

- **`data/files/`** (raw copies of ingested PDFs/docs): `_prune_old_ingested_files()`
  (`bot.py`), daily job `periodic_file_retention`, deletes a file ONLY when
  BOTH its filename matches a `meta.documents` source (i.e. already fully
  ingested — chunks + embeddings already in Chroma/meta.db, so the raw
  file is pure backup) AND its mtime is older than `FILES_RETENTION_DAYS`
  (default 90; **VM `.env` sets 30 since 2026-12-20** — owner's call after
  the disk filled mid-build and the deploy left the bot down; the same day
  the unused `data/hf_cache` (1.1G, reranker/BGE both off) was deleted —
  re-enabling either re-downloads it). Never touches an unconfirmed/orphan/in-flight file.
  Since 2026-12-23 (owner OK) the same window also deletes files the orphan
  scan confirmed as learned under another label (`_DEDUP_CONFIRMED`) and
  files dropped via /failed 🗑 (`_IGNORED_FILENAMES`) — both were kept
  forever before. Since 2026-12-24 a supported-format file whose content
  hash matches `documents.file_hash` (learned under another label — the
  orphan scan already skipped it that way) counts as learned too; 85 such
  PDFs were stuck. Unsupported formats (.mp4/.html/.zip…) are still never
  pruned — the owner cleared the ≥90-day ones by hand that day (~2.4GB).
  A name still in the retry queue or /failed is skipped. Added
  2026-08-09 — this directory previously had NO retention at all, growing
  unbounded on every single ingest (unlike `data/wiki_history/`, which
  already had the 20-snapshot-per-topic cap below).
- **`data/wiki_history/`** (pre-rewrite consolidation snapshots): capped
  at `WIKI_HISTORY_KEEP_PER_TOPIC` (default 20) per topic — see Wiki
  system section above.
- **`data/loop_stalls.log`** (event-loop stall stack dumps): appended by
  `_loop_stall_dumper`, rotated to `.log.1` past 2 MB (one generation
  kept). Written IN ADDITION to the stdout log on purpose — the watchdogs
  restart with `up --force-recreate`, which replaces the container and
  takes its `docker logs` with it, so before 2026-08-26 every auto-restart
  reported the symptom and deleted the stack dump that explained it.
  `data/` is a bind mount, so this copy survives the restart.
- **`/tmp/thesis_hang_diag/`** (host side, `auto_pull.sh`): newest 10
  files. `capture_hang_diag` snapshots `docker inspect`/`stats`/`top` +
  800 log lines BEFORE either watchdog's force-recreate, for the same
  reason. Every step is `timeout`-bounded and the whole function is
  best-effort — it must never block or fail the restart it precedes.

## /failed_clear & [🗑] = permanent delete (never re-queue)

`/failed_clear`, `[🗑 #N]` (`/failed`), `[🗑 영구 무시 #N]`
(`/recover_orphans`) all do the same: remove from `_INGEST_FAILED`; add
filename → `_IGNORED_FILENAMES` (`data/ignored_filenames.json`); add URL →
`_IGNORED_URLS` (`data/ignored_urls.json`); orphan scan also deletes the
`data/files/` copy. The item is GONE — not pending/retry/waiting.
Suppressed across orphan scan, URL ingest, forward relay, re-forward
dedup. Never describe it as "moved to pending".
- **Revival is `/unignore <url|조각>`** (substring match; `/unignore all`
  clears every ignored URL), which also updates the in-memory sets so no
  restart is needed. This section used to say "revive only by
  hand-editing those JSONs + restart" — that predates the command and
  was still there on 2026-08-20; don't send the user editing JSON by
  hand. `_LOOKUP_GUIDE_TEXT` likewise called `/failed_clear` "복구 불가",
  fixed in the same pass.

## Wiki system (don't regress)

- **Daily budget** ₩2,000 (`config.WIKI_DAILY_BUDGET_KRW`, raised from
  ₩1,000 2026-08-09 per user request; `.env`-overridable like any
  `os.getenv` default — `.env.example` already showed 2000 while the
  code default was still 1000, so this also closes that drift. If the
  live VM `.env` has this var set explicitly, it still wins over the
  code default — verify there too if the actual cap doesn't match).
- **Batch** hourly on the hour KST: `run_repeating(3600, first=next
  top-of-hour)`, recomputed each boot. Daily ₩ cap resets KST midnight;
  once hit, rest of day no-ops. `WIKI_BATCH_HOUR` DEPRECATED (back-compat).
- **Digest throttle**: "what it learned" digest once per KST day
  (`wiki.digest_sent_today`/`mark_digest_sent`, `data/wiki_last_digest.json`).
  Budget-block + contradiction alerts exempt (already deduped). Fails open.
- **Lint** (₩0, no LLM): `wiki.lint()` — index + one pass/page; flags
  stale single-source (1 doc, >30d → merge/delete cand), unresolved
  `## ⚠️ 검토 필요`, missing pages (index record whose `.md` is gone).
  Persists `data/wiki_lint.json`. Refreshed hourly by `_wiki_batch_job` +
  `/wiki_lint`. Dashboard health panel (`_render_lint_panel`) + Telegram
  cmd. NOT an actionable alert. (Orphan cross-link check dropped = noise;
  vault `log.md` changelog deliberately not added.)
- **Deleted topics permanent**: `data/wiki_deleted_topics.json`;
  `wiki.is_topic_deleted()` checked at `enqueue`/`backfill`/`run_batch`.
  Revive only by hand-edit + restart.
- **Drain temp budget clears immediately**: `drain_queue()` try/finally
  `clear_temp_budget()` (skipped only on `CancelledError`) → reverts to
  the daily cap instantly, not at midnight.
- **Query-first** (`WIKI_QUERY_FIRST=1` default): Q&A includes wiki
  knowledge before vector-only RAG.
- **Channel dup suppression**: an all-duplicate channel ingest sends no
  "♻️ 이미 있음" when `notify_chat_id != msg.chat_id`.
- **SQLite hardening**: all sites (cost/meta/qna/pending.db + dashboard)
  use `timeout=30` + `PRAGMA journal_mode=WAL`.
- **Merge = append-only + periodic consolidation** (`_merge_topic` by
  page size): new/empty → LLM; <30K chars → append dated section (₩0);
  ≥30K → LLM rewrite. `CONSOLIDATION_CHARS=30000`, `MAX_PAGE_CHARS=30000`,
  `MERGE_MAX_TOKENS=12000` (code default; the live VM `.env` sets 32000).
  Consolidation ~₩55, intended every 1–2 wk/topic.
  Don't revert to full-rewrite-every-merge (lossy — 236-source "AI" page
  lost early info).
  - **Hysteresis (2026-12-05):** a rewrite comes back about 30K chars,
    so hot pages re-crossed the trigger on the next append. Nov 2026 had
    253 rewrites across 23 topics (구글 16×), which was 93% of wiki spend.
    Now a page is re-consolidated only after `CONSOLIDATION_MIN_NEW_CHARS`
    (10000) of new material since the last attempt. The length is kept in
    the index as `consolidated_len`. A guard-refused attempt also sets it,
    so it isn't retried and re-paid on every batch.
  - **Input cut floor:** the merge input is cut at no less than 2 ×
    `CONSOLIDATION_CHARS`. When the cut equalled the trigger, every rewrite
    dropped whatever lay past 30K chars, i.e. the newest appended sections.
    Don't lower the floor back to the trigger.
- **Source links point at FILE NAMES (2026-12-07)**: Obsidian resolves
  `[[X]]` by file name, not title. Every page write (append, consolidate,
  `/wiki_fix`) runs `obsidian.fix_wikilinks`, which turns a `[[title]]`
  that resolves to no file into `[[file name|title]]` (`\|` inside a
  table row). Don't drop that call — the LLM keeps writing `[[title]]`.
  Live before the fix: 10,942 of 16,014 links dangling. The one-off pass
  over existing pages is `wiki.fix_links_once` (state
  `data/wiki_links_fixed.json`; bump `_LINKFIX_VERSION` to re-run).
  Readers of `[[…]]` (dashboard `wiki_render`, Telegram `/wiki`) show
  the part after the pipe — a new reader must do the same.
- **Dashboard full rebuild rests between chunks (2026-12-07)**: a
  `_TPL_VERSION` bump re-renders ~2,000 pages in the BOT process, 200
  per call (~80s CPU each). Back-to-back chunks held CPU >90% for 15+
  min and the auto_pull watchdog restarted the bot (2026-12-06, -07).
  After a call that deferred pages, `render_wiki` now skips calls for
  `WIKI_RENDER_REBUILD_GAP_SEC` (240). Don't remove the gap or raise the
  per-call cap without re-checking that watchdog.
- **A new wiki topic must NOT re-render every page (2026-12-08)**: the
  topic list used to be in the render-cache fingerprint because every page
  inlined the 3,400-topic sidebar, so each of the 6–25 topics/day the batch
  creates restarted a full ~2,400-page rebuild (200 pages per ~5 min,
  60–100s each, i.e. nearly always rebuilding). The sidebar is now one shared
  `wiki/_nav.js` (served gzipped by `server.py`), and a topic-set change
  re-renders only pages whose .md mentions an added/removed name (autolinks).
  Don't inline the sidebar again or put the topic list back into `fp`.
- **An idle `render_wiki` call must stay cheap (2026-12-08)**: with nothing
  stale it still parsed the 11.9MB `wiki_render_cache.json` (1.07s), dumped
  it again (0.32s) and rebuilt the 13.3MB wiki `index.html` every tick
  (3–6s/tick live). The parsed cache is now held in memory keyed on the
  file's mtime+size, the file is written only when entries changed, and
  `index.html` only when `_WIKI_INDEX_SIG` (cache key, wiki_index.json,
  lint file, stats, KST hour) moved. A new input to the index page must
  join that signature, or it will stop updating.
- **One company under two names** (owner 2026-12-30, 인텔/INTC;
  `agent/wiki_dupes.py`): one model call reads all topic names and proposes
  pairs, `/wiki_dedup ok <numbers>` merges them. Never merge without that
  answer: it is irreversible. The KG side goes to `data/kg_aliases.json`
  (`kg.approve_alias`), which acts like `_ENTITY_ALIASES`; the boot sweep
  rewrites old edges. `_save_alias` repoints older aliases, because
  `resolve_topic` follows one step only.
- **Topic split gate**: `_split_multi_topic` splits single spaces only
  when ALL fragments are known topics (index/alias); explicit delimiters
  `,;/·` always split.
- **Loss guard on LLM rewrites**: a full-page consolidation rewrite that
  comes back under ~50% of the original length is refused and falls back
  to a safe append instead of silently losing history; every pre-rewrite
  version is snapshotted to `data/wiki_history/` first (2026-08-01 fix,
  kept per-topic to the newest 20 snapshots — 2026-08-09 — so history
  doesn't grow unbounded).

## 🔖 Link archive (`src/links/`, `src/store/bookmarks.py`, 2026-12-06)

Owner request: keep ORIGINAL links findable, incl. ones never learned.
- The 🔖 channel **saves only — never learns** (no notes, no RAG, no LLM
  call; ₩0). Don't route it into `_ingest_message` or the notes pipeline.
- Copies (owner chose 나+다): archive.org Save Page Now + a VM copy in
  `data/bookmarks/<id>.md|.pdf`. The VM copy uses `load_url(free_only=True)`
  / `load_youtube(free_only=True)` — those flags exist to skip Gemini
  (PDF OCR, YouTube transcription) and the OpenDART cap. Don't drop them.
- Binding: `/links_bind` posted in the channel → owner confirms in DM →
  `data/bookmarks_channel.json`. `.env LINKS_CHANNEL_ID` overrides.
- `/links` and the dashboard 🔖 Links page list 🔖 items ONLY (owner
  2026-12-06: notes/RAG-only items must not appear). A saved item that
  was also sent to notes/RAG gets 📝/🧠 via `_learned_map()` (read-only on
  notes.db/meta.db, keyed by `url_key` / "file:<name>", cached by row
  count + newest timestamp). The page is a shell fed by `/links/api`.
- Confirmation = one owner-DM message per post (「🔖 링크 보관함에 보관
  완료」, shaped like the 학습 노트 one; owner 2026-12-06), edited when the
  copies finish. `reply_chat` says where a row's message lives — '' on
  older rows means the channel reply. Never edit by reply_id alone: DM
  and channel message ids are separate sequences.
- Retry job `bookmark_copy_retry` (30 min, ≤3 attempts) only edits that
  message; it never sends a new one.
- Categories are the OWNER's own (`cats` table; dashboard ＋/rename/delete,
  delete moves links to 미분류). Nothing preset — the owner removed the
  notes buckets on 2026-12-06 and does not use #tags. A link lands in
  미분류 and is filed on the dashboard (per-row dropdown, or ☐ multi-select
  + bottom bar). No LLM classifier/titler (saving = ₩0).
- Study-note categories: NO auto-classification (owner 2026-12-06: "자동분류
  지워, 내가 직접 할게"). The synth prompt no longer asks for a CATEGORY,
  every new note is saved as 미분류, and the boot job only fills an empty
  category with 미분류 (₩0) — the LLM classifier, its version-gated
  re-classify-all pass and the owner-examples append were removed. The
  owner files notes from the dashboard badge (pick-one menu; 📥 미분류
  filter). The 🔖 links stay the same way: a short-lived LLM auto-filer was
  written and dropped the same day for cost. Don't re-add either unasked.
- Files posted to the 🔖 channel are NOT copied to the VM (owner,
  2026-12-06, cost): the Telegram post is the original and the row keeps
  its t.me link (`tg_link`), which the dashboard opens. Rows from 728e099
  (download version) keep `data/bookmarks/files/…` and still open from it;
  that dir stays out of the daily backup. Learned files (notes source_ref
  = file name, RAG source = `tg-doc:<uid>:<name>`) only link to a saved
  file by name; the 90-day `FILES_RETENTION_DAYS` prune stays on.
- Start cut-off: `settings.since` in bookmarks.db is pinned on the first
  boot of the version that added it (owner 2026-12-06: start fresh). The
  Links page and /links hide every 🔖 item created before it —
  hidden, never deleted. Show all again: set it to ''. Timestamps are
  normalised to KST first (meta.db stores naive UTC).
- Order = post order (owner 2026-12-06): `created` is Telegram's post
  time (`_posted_at(msg)`), not handling time, and lists sort
  `created DESC, msg_id DESC`. A batch held during a restart is handled
  concurrently in the same second and would otherwise scramble.
  The dashboard groups rows into 월 → 일 `<details>` (same CSS as the
  notes page; newest day open), built client-side as `/links/api` pages
  arrive, so 더 보기 rows land in their own day.
- **A text-only post is kept as itself** (owner 2026-12-14; it used to be
  refused with 「링크나 파일이 없는 글이라 보관하지 않았어」): `bookmarks.add_text`,
  `url_key` = `tgtext:<sha1 of the whitespace-normalised text>` (same text
  twice = one row), title = first line, full text in the `body` column
  (searched) + `data/bookmarks/<id>.md` (the 📄 page). No archive.org and
  no copy job — `needs_work`/`archive.process` skip `tgtext:` like `tgfile:`.
- Nothing enters the 🔖 archive automatically — only what the owner posts
  to its channel. A notes-failure auto-stash existed briefly and was
  removed the same day (owner: it doesn't fit the channel's purpose).

## ⌨️ Dashboard command console (`src/dashboard/console_render.py`, 2026-12-15)

Owner request: run /commands from the dashboard in a window. Every page
loads one shared `<token>/console.js` (wiki pages via `_nav.js`, so no
`_TPL_VERSION` rebuild): ⌨️ button bottom-left / Ctrl+K. It reuses the
archive search box's bridge — POST `/ask` → `dash_queries.db` → bot
`_dash_query_worker` → `_run_dashboard_command` — so nothing new on the
server and the same token check + flood cap apply.
- `_DASH_COMMAND_HANDLERS` is bot.py's `cmd_*` PLUS every `CommandHandler`
  the app registered (folded in just before `run_polling`), so module
  commands (/links, /notes, /alpha) run too.
- `_DASH_MUTATION_COMMANDS` → `confirm()` before sending; `_DASH_PAID_COMMANDS`
  → 💰 tag. Still not a security boundary (see the note above those sets).
- console.js is pure ASCII (`_ascii_js`): the stdlib server sends .js
  without a charset to non-gzip clients and Korean came out garbled.
- Its colours are the shared tokens re-scoped to `#dash-console` (regex in
  `_scoped_tokens`, so preflight §7 doesn't count it as a new palette).

## 🧪 Alpha Lab (`src/analysis/`, `src/dashboard/alpha_render.py`, 2026-12-14)

Owner request: turn the dashboard's data into numbers to ANALYSE, kept on
its own page ("분석용이라서 따로"). Method borrowed from Morgan Stanley's
AlphaLab (github.com/morganstanley/MSML `projects/alpha-lab`); the owner's
`~/stock` runs the experiments, this repo only produces their input.
- **₩0, no LLM, read-only on kg.db/meta.db** (except the past-doc backfill below). `signals.update()` folds new
  KG edges into `data/alpha/signals.db` by `edges.id` (job `alpha_signals`,
  15 min, `asyncio.to_thread`, a lock stops overlap). Per run ≤100k edges in
  5k batches with a 0.2s pause — the first deploy backfills the whole graph
  over a few hours on purpose (GIL, see 「씹힘」). Don't raise the cap
  without watching loop stalls.
- Correct only because the boot sweeps UPDATE edges in place (ids stable)
  and `ts` = insert time (dates advance with id). A KG change that
  re-INSERTs old edges, or back-dates `ts`, double-counts — reset
  `state.last_edge_id` (delete signals.db) if that ever happens.
- Entities keyed by `kg._canon_key` (same key as the merge sweep); the
  stop list is applied at READ time. `docs` = distinct documents per day,
  not edges.
- **Point-in-time rules (the「Critic」):** date = the KST day the KG recorded
  it (when we knew it), never a publish date → t's numbers trade from t+1.
  Docs extracted >2 days after ingest = `late_docs`, excluded from the surge
  score. Days with no docs (`gap`) or KG < 50% of ingested (`low`, budget
  cap / downtime) are MISSING, not quiet. Shown on the page as 검증 체크 and
  written to `checks.json`. Don't drop these to make a chart look smoother.
- Exports (only after the backfill is caught up, ≤ hourly):
  `data/alpha/mentions_daily.csv` (entities with ≥3 docs), `coverage.csv`,
  `checks.json`; downloadable at `/<token>/alpha/export/<name>` (fixed name
  list, basic-auth + token). Host path `~/Thesis/data/alpha/` for `~/stock`.
- **Past-doc backfill (owner 2026-12-16 "백필해줘") — the ONE LLM cost here.**
  meta.db starts 2026-05-06 but the KG went live 2026-06-24 (`live_start()`
  = first edge's KST day); 45,575 docs in between were never extracted.
  `analysis/kg_backfill.py` (job `alpha_kg_backfill`, 2 min, 60 docs/run,
  concurrency 4) runs them through `kg_extract.extract(strict=True)` under
  its OWN cost purpose `kg_backfill` (≈₩0.5/doc). **No daily cap** since
  2026-12-18 (owner: run to the end, then Telegram) — `KG_BACKFILL_CAP_KRW`
  caps it again (0 = off); the old `KG_BACKFILL_DAILY_KRW` is ignored on
  purpose (`.env.example` shipped it as 5000). When `rebuild()` folds the
  finished backfill in, the next `alpha_signals` run DMs the owner once
  (`kg_backfill.done_notice`, state `bf_notified`). A doc is marked done
  (`signals.db` `bf_done`) only after a successful call. These docs are
  dated by ARRIVAL (`ingested_at`, KST), not by extraction — their edge `ts`
  is the re-read day. `update()` SKIPS them (counted as `prelive_waiting`);
  when nothing is left, `rebuild()` re-folds everything in date order into
  a side file and swaps the tables in one transaction, so first_date and
  new_links are right and the page never shows a half-filled May.
  `coverage.csv` gains `basis=arrival` on those days (stock reads `flag`
  only — empty flag still = normal day). Entity spelling there follows the
  canon at extraction time — said in 검증 체크 「과거 문서 백필」.
- **Only ⭐ 지금 유효한 것 is open** (owner 2026-12-24: "유효한 것만 …
  설명등등은 모두 접는 방식"): the ①~⑨ rows the runner marked
  `significant`, one line per bundle, one column per holding period.
  Everything else is a closed `<details>` whose summary carries the state
  (⭐ count, ⚠️). 탐색 rows (⑤⑥, and ⑦'s 내 유니버스) stay out of that table —
  they are the sample the hypothesis or item list came from. New prose goes
  inside a fold.
- Telegram parity: `/alpha` (owner only) = the same surge list + warnings.
- Nav: `🧪 Alpha` sits right before `🌌 Universe` on every page (owner
  2026-12-15). Wiki pages bake the topbar in, so old pages get the link
  from the shared `_nav.js` (`_NAV_JS_REV`; bump it when that script
  changes) instead of a `_TPL_VERSION` bump that re-renders ~2,400 pages.
- **Experiment RESULTS show here only** (owner 2026-12-15: stock's own
  AlphaLab dashboard is for other work). The campaign runs with workspace
  `~/alpha_mentions` (host, OUTSIDE the repo — AlphaLab's agent has a shell),
  bind-mounted `:ro` at `/app/alpha_lab` (`ALPHA_LAB_DIR`). `analysis/lab.py`
  reads `experiments.db` via a copy in `data/alpha/lab_snapshot/` (a WAL db
  can't be opened on a ro mount), `adapter/manifest.json` for the metric
  and direction, `playbook.md`, `output/04_milestone_*.md`. Missing folder
  = "not connected", never an error. The host folder must exist (VM user)
  before the mount first deploys, or Docker creates it root-owned.
- **Event campaigns ①~⑦** (owner 2026-12-17): `~/alpha_campaigns/<name>/`
  (same layout) mounted `:ro` at `/app/alpha_campaigns`
  (`ALPHA_CAMPAIGNS_DIR`), one snapshot dir each under
  `data/alpha/campaign_snapshots/`. Rows `<bundle>__h<1|5|20>`; all
  rows sit in each campaign's fold. Missing folder = "아직 실행 전".
- Reading rules on that section (don't undo): no best-so-far sparkline
  (the runner re-runs everything daily in one order, so it isn't an
  improvement curve) · `flagged` rows are never "best" · `analyzed` =
  "판정 불가" (no result), `cancelled` excluded from the count · the
  playbook is the runner's per-run verdict summary, not strategist lessons.

## 🔟 텐배거 (`src/analysis/tenbagger*.py`, `src/dashboard/tenbagger_render.py`, 2026-12-27)

Owner request: stocks that rose 10x inside the last 10 years (US + KR; JP,
TW, CN, HK added the same day — `tenbagger.MARKETS`), on their own page right after 🌌 Universe in every nav.
- **The collector is a separate process** (`python -m src.analysis.tenbagger`,
  started by the bot's hourly `tenbagger_collect` job when `due()`: weekly,
  after Sunday 10:00 KST). ~20,000 Yahoo calls at 1/s, so a round takes
  hours; it is resumable per symbol. Don't move it into the bot (GIL) and
  don't await it in the job (PTB waits for jobs on stop → slow deploys).
- `data/tenbagger/tenbagger.db` (in the backup for the `story` table) →
  `report.json` → page. The browser recomputes every number from the rows.
- Definitions are in the module docstring AND the page's 「기준·출처·한계」
  fold: change both. Impossible weekly jumps and 10x rises that hang on an
  unconfirmed split step are left out but listed. Delisted stocks are missing (survivorship) — the page
  says so at the top; don't drop that line.
- Reasons come from the Claude plan (₩0) in bundles of 12 every 10 min
  (`tenbagger_story`). Claude paused, off or unusable → Gemini
  `ANSWER_MODEL` writes that bundle (paid, purpose `tenbagger`; owner
  2026-12-27); Claude merely busy → wait. A failed Gemini call pauses the
  backup 1h. Labelled 「클로드/Gemini 의견」 per stock because nothing checks them against articles. The same call picks 1–2 themes
  from the fixed `THEMES` list (free wording wouldn't link stocks); a
  renamed theme orphans stored rows.
- **Splits, mergers, capital cuts** (owner 2026-12-27, every market): Yahoo
  misses some. `look()` = apply listed-but-unapplied splits → flag steps that
  look like a split (1/n or n, turnover flat) → second look for stocks near 10x
  or suspicious. KR = Naver 수정주가, always believed. US/JP/CN/HK = Naver's
  foreign chart, NOT known to be adjusted: only where the two part, the calmer
  one is believed, and agreement never clears a flag. TW = FinMind's official
  lists. Don't let the foreign chart win outright. A changed rule = bump
  `_PX_VER` (all prices are re-read: only tenbaggers' bars are stored).
- Keys: US/KR bare, the rest with Yahoo's suffix (Shenzhen and KRX codes
  collide). Adding a market = one `MARKETS` row + `symbol()` + the page's
  cap bins; the running round picks it up without refetching the others.
- httpx INFO is silenced in the child: the DART key is in the URL. The SEC
  User-Agent uses a generic contact, never the owner's address.
- The page fills while a round runs (owner 2026-12-27): `publish_if_due`
  every 5 min, SEC/CN figures start with the prices, DART after US+KR, and
  reasons start for rows whose figures arrived. Don't gate it on `done`.
- **Audit of the live list (2026-12-30)** led to two rules in `build()`:
  `careful()` = a row still flagged `odd` shows the smaller of the multiples
  with/without the unconfirmed step (Duke Robotics 294x → ~12x, an unlisted
  25:1 reverse split); `buyable()` = a new CN listing's opening run of limit-up
  weeks is cut before the low is looked for.
- **Stored bars have no volume** (`pack()` keeps date + close). Until
  2026-12-30 `build()` handed them to code that unpacked three fields, so
  every publish since f382c82 crashed and the page kept its old file; the
  test had used fresh bars. Test `build()` on bars that went through
  `pack()`. The unconfirmed steps are kept in `ep["st"]` for that reason.
- **Only prices since the formal listing count** (owner 2026-12-30), and the
  cap at the low uses the share count of that time: `tenbagger_shares.py`,
  rules in its docstring. Don't cut a KOSDAQ→KOSPI or TPEx→TWSE move (both
  boards are formal). Share counts are used as ratios only; `sl` ≥ 1.5 (low →
  10x) = 「증자 많음」. A missing count falls back to today's, labelled 추정.
  FinMind has two readers now: both go through `_finmind_wait()`.
- **Page fields are recomputed from stored bars** (`episode_row`): a new one
  = bump `_REP_VER`, and the hourly job republishes without fetching. 반짝 =
  under 4 weeks at 10x in all. 패턴 (owner 2026-12-30) splits rows by one
  trait and compares the index-relative year after 10x (rank test, only |z| ≥
  2.6 is called a difference); it compares tenbaggers with each other. What
  sets them apart BEFORE the rise needs bars of the others, which are not
  stored: don't word it as a predictor.
- Company links open Stock's `/lookup/<Yahoo symbol>` at
  `STOCK_DASHBOARD_URL` (`.env` only: it holds Stock's token and this repo is
  public). Unset = Yahoo.
- Yearly figures: SEC (US) · DART (KR) · EDINET (JP, needs `EDINET_API_KEY`
  in `.env`) · FinMind (TW, 24s apart: the ~300/h quota is shared with the
  Stock bots by IP) · Eastmoney (CN, HK). Yahoo only fills gaps. A new
  source = bump `_FIN_VER`, which redoes the figures without the prices.
- A figures source that failed is asked again by itself, three hours later
  and at most three times a week (`owes_again`, 2026-12-31: one TWSE timeout
  left the banner up until Sunday). A stock list still waits for Sunday.
- Labels in the detail chart pick their own free spot (`chart()` in the
  render file); 10x and the peak share one label when they nearly coincide.
- Request shapes come from the Stock repo (and AkShare for Eastmoney), but
  Stock's files are not read: they live outside this container.

## 🧭 연구나침반 (`src/dashboard/compass_render.py`, `src/analysis/compass_tg.py`, 2026-12-31)

Owner request: use the contest app here too, right after 🔟
텐배거 in every nav. Called 연구나침반 since 2027-01-01 (owner; was
논문나침반) on every page and on the contest site (submitted
as 「근거나침반」, the name in the application form).
- **A change to the app changes its 「사용법」 in the same commit**
  (`app/static/guide.js`, KO + EN; owner 2027-01-01). Its `tests/test_guide.py`
  fails when the guide names a button that is gone or a screen text has no
  English. Ours: `_LOOKUP_GUIDE_TEXT` section 19.
- **Two sites, one app** (owner 2026-12-31): the public contest site runs on
  Gemini only; ours is a private copy (`my-compass`, its own bucket, secret
  `/k/<key>/` path) that asks the Claude plan first, then Gemini. The plan must
  never serve the public site: Anthropic doesn't allow routing other people's
  requests through a personal plan (code.claude.com/docs/en/legal-and-compliance).
  A later public release uses the user's own API key.
- `COMPASS_URL` in `.env` = the private address, written by `my.sh`. It is a
  secret; never put it in this repo. Unset = the public site.
- **NTIS answers registered IPs only** (2027-01-01: 「접근 허용 IP가 아닙니다」) and
  Cloud Run has no fixed IP, so the app's NTIS search goes through
  `/relay/ntis` on the dashboard server (`NTIS_RELAY` there; same key on both
  sides). If this VM's IP changes, change it in the NTIS 활용신청 too: the key dates
  from May 2026, before the June move (most likely the old IP, not checked).
- The page only FRAMES the site (`config.COMPASS_URL`). Don't copy the app's code in
  here, and don't publish it in this repo (public, contest still running)
  without the owner's OK.
- The app must stay frameable: no `frame-ancestors` / `X-Frame-Options`
  there (a test in the app checks it).
- **Two looks, one app** (owner 2026-12-31): the contest site keeps its own
  design, the framed one wears ours. The page sends the live token colours in
  `?skin=`; layout tweaks for the frame are the `.guest` rules in the app.
- `/compass <질문>` only builds a link (`#ask=`): the owner approves the plan
  on the web page. Stock data never goes into it.

## 🎤 KIND IR → 노트「IR」+ RAG (`src/ir/`, 2026-12-20)

Owner request: every KIND IR자료실 PDF, from 2026-12-21, learned daily
at 18:00 KST into study notes (category 「IR」) AND RAG.
- **KIND blocks cloud IPs** (2026-12-20: 403 from this cloud session, the
  us-central1 VM and an asia-northeast3 test VM — even with a browser
  UA; 200 from the owner's home PC). OpenDART is not a substitute: it
  carries only the 기업설명회 *announcement* (Stock's `dart_feed` classifies
  it as category IR), never the IR materials. (2026-12-20 this line said
  "OpenDART has no 기업설명회 filings" from a 7-day check of one 공시 type —
  wrong; Stock reads them. Check a sibling repo before a "no data" claim.)
  So the **owner's PC fetches**
  (`src/ir/kind_ir_fetch.ps1`, Windows Task Scheduler) and POSTs each PDF
  to the dashboard `/<token>/ir/upload` (token-gated, no basic auth, raw
  body streamed to disk — the dashboard is capped at 200 MB). Don't move
  the fetch into the bot "to remove the PC dependency" without re-testing
  KIND from that IP first.
- `data/ir_inbox/{pending,done,failed}/<KIND id>.json|pdf`; the id makes a
  re-upload a no-op before any spend. Job `ir_inbox_daily` (run_daily
  18:00 KST) + an evening-boot catch-up; serial, 1500s per item; ok only
  when note AND RAG both exist; 3 failed runs → `failed/`. One Telegram
  summary per run, silent when nothing was parked. `/ir` status,
  `/ir now` (paid). Only a note CREATED by this job is set to IR — a
  dedup hit keeps the owner's own category.
- **Alpha ⑧ `ir_events`** (owner 2026-12-20 "IR 한 이후에 주가흐름"): the
  same PC run also POSTs the list ROWS (KIND posting id, company id, date —
  no PDF) to `/<token>/ir/list` → `src/ir/events.py` merges them into
  `data/alpha/ir_events.csv` (keyed by `ir_seq`, `first_seen` = day we got
  it). Once, it walks the list back month by month to 2018-01, 36 months per
  run (`backfill_month.txt` / `backfill_done.txt` in the PC state dir). The
  campaign itself lives in **Stock** `bot/alpha_events.py` `_ir_events`
  (reads the host file like `mentions_daily.csv`); this repo only lists it
  in `lab.CAMPAIGNS` + `_CAMP_PLAIN`. Its baseline is "same-day events of
  the campaign", so it carries a CONTROL group (IR companies with no IR in
  the last 30 days, 20/day by hash) — without it 「IR 전체」 is 0 by
  construction. `code` = KIND company id + "0" (common share; verified on
  HLB바이오스텝 278650 · 엑셈 205100) — Stock drops codes with no bars.

## Study notes (`src/notes/`, 체화 channel)

Separate subsystem from the main RAG archive/wiki — own vault
(`data/notes/*.md`) + own SQLite (`data/notes.db`), no daily cost cap
(user decision 2026-08-09: capped wiki/KG instead, left this one open).

- **Dedup is notes-internal ONLY — do NOT re-add the RAG cross-check.**
  `channel.ingest_file()` used to skip the note when the file's hash was
  already in the RAG archive (meta.db) — added 사용자 요청 2026-07-24,
  **REVERSED by the same user 2026-08-20** ("♻️ 이미 학습된 자료라 노트는
  생략했어" blocked noting docs that were RAG-learned but never noted).
  The archive serves retrieval; the notes serve re-reading/체화 — being
  in one must not block the other. Only a duplicate within notes itself
  (same `source_ref`, or same `content_hash`) is skipped. The
  `ArchiveDuplicate` exception + its telegram.py handler were removed in
  the same pass.

- **Content-level dedup** (`notes.content_hash`, 2026-08-09):
  `channel.ingest_text()`'s original dedup was `store.note_id_by_source()`
  — an exact match on `source_ref` (URL or filename) only. Reproduced the
  gap against a scratch DB: the same article reposted under a URL that
  only differs by a `?utm_source=...` tracking param, or the same file
  re-uploaded under a different filename, both sailed past that check and
  paid for a full LLM synth twice. Fix adds `content_hash` =
  `meta.compute_body_hash(raw_text)` (reused from the RAG archive's own
  dedup, not reimplemented), checked via `note_id_by_content_hash()`
  BEFORE `synth.synthesize()` is called — a hit skips the LLM call
  itself, not just the duplicate note file. Legacy notes (predate the
  column) have `content_hash=NULL` and never false-positive match.

## Knowledge graph (`src/store/kg.py`)

SQLite-only trial store (`data/kg.db`), no graph DB — (src, relation,
dst, confidence, doc_id, ts) triples extracted from summaries by Claude in
bundles of 10 docs, Gemini Flash-Lite as fallback (`agent/kg_batch.py`). Self-contained/trivially-removable by design; don't import
other project modules into it beyond `config` and lazy `kg_ignore`.

- **Daily budget** ₩2,000 (`config.KG_DAILY_BUDGET_KRW`, raised from
  ₩300 2026-08-09 per user request — same change, same day, as the wiki
  budget raise). Counts Gemini calls only; past the cap docs wait in the
  queue for Claude or KST midnight; manual `/kg_extract` is unaffected.
- **Entity/relation canonicalization is FORMAT-only** (`_canon_key()`,
  `_resolve_entity` / `_resolve_relation` at insert time, plus the
  boot-time `merge_duplicate_entities()` / `merge_duplicate_relations()`
  sweeps, committed per canon-group so the write lock never outlasts a
  concurrent `add_edges()`'s 30s busy_timeout). Do NOT turn it into a
  synonym/meaning merger.
- **The ONE exception: `_ENTITY_ALIASES`** — a hand-curated 1:1
  transliteration dict (canonical form = the **English** spelling, e.g.
  엔비디아→NVIDIA), listing only pairs observed with both spellings live;
  `_ALIAS_CANONICAL` pins the display form — the boot sweep applies it
  even to a lone variant (only "엔비디아" edges, no "NVIDIA" yet; that
  case used to be skipped until 2026-12-04). **Dropping an alias later does
  NOT undo a merge** (the boot sweep rewrites edge rows). Adding one is
  irreversible, so **confirm the affected edge counts with the user
  first, exactly like `_ENT_STOP` below** — a wrong alias silently
  attributes one entity's edges to another. "메타" is a known-risk entry
  (also the Korean prefix of "meta-") the user accepted on 2026-08-20.
  History + counts: `docs/incidents/kg-canonicalization-and-aliases.md`.
- **`_CORP_SUFFIXES` strips English suffixes only as a word at the END**
  (2026-12-01; it used to strip "Inc/Corp/Ltd" anywhere — Incyte→"yte").
  The fix newly merged ~264 groups (~2,750 edges, e.g. Intel ← Intel
  Corporation) after an owner-reviewed dry run of all 285 groups.
  **`_NO_SUFFIX_MERGE`** keeps 21 bare names (News, Target, SDI, M3, S-1,
  Nasdaq …) from absorbing their "<name> Corporation" form — they are
  common words or other entities here. Changing the regex or that set
  re-keys entities → irreversible boot-sweep merges: dry-run and confirm
  with the owner first, same as an alias.
- **Adding a term to `_ENT_STOP` DELETES data.** `purge_junk()` runs at
  every boot (`bot.py`) and removes every edge touching a stopword
  entity, so a one-word edit is an irreversible mass delete: "투자자"
  (~1,162 edges) and the analyst ratings "buy"/"sell"/"hold" (BUY alone
  ~1,186) were added 2026-08-20 by user request, alongside the
  시장/기업/업계 generics already there. Matching is EXACT, so
  "기관투자자" · "투자자 보호" · Buyback · Sellside · Holdings · HBM all
  survive. Confirm the edge count with the user before adding a term.
- **Do NOT "optimize" the boot sweeps into an early exit.** They cost
  ~206s per boot on the live graph even with nothing to do (42s purge +
  79s entity + 85s relation, all full scans) and that looks wasteful,
  but the obvious guard — skip when no new edges arrived — silently
  breaks the case that matters: adding a stopword or alias changes what
  counts as junk/duplicate WITHOUT adding any edge, so the sweep would
  skip and the change would never apply. That is exactly the failure
  that hid the 투자자 stoplist entry for two deploys. Any future guard
  has to key on the STOPLIST/ALIAS contents too, not just edge counts.
- **`context_for` (every Q&A) matches names, not edges** (2026-12-23): an
  in-memory SQLite table of distinct entity names (incremental by edge id,
  full rebuild hourly, ~67 bytes/name) is LIKE-matched, then edges come
  back via the src/dst indexes. Same rows as the old full scan (verified on
  a 1M-edge synthetic graph: 3.2s → 0.06s); the scan stays as fallback.
- **Hub-entity view**: `top_entities()` is already the "important nodes"
  query (`GROUP BY entity ORDER BY count DESC`) — don't reinvent this.

## Retrieval (`src/agent/retrieve.py`)

- **벡터는 1536차원이다** (2026-10-21, 사용자 결정). 3072차원 HNSW가
  10.68GiB로 봇 메모리 11g의 95%+를 차지해 Q&A·OCR이 거절됐고, 호스트에
  한도를 올릴 RAM도 없었다(`free` available 1.6Gi, 스왑 2/2Gi). Matryoshka
  절단 품질은 라이브 92만 벡터로 먼저 쟀다 (`scripts/embed_dim_check.py`:
  1536 recall@10 0.975, 원래 top-3 100% 유지; 768은 0.918).
  - 전환은 `src/store/chroma_migrate.py`가 **부팅 때 한 번** 한다(₩0,
    API 재호출 없음): 옛 `data/chroma`를 열지 않고 HNSW 파일을 `pread`로
    읽어 앞 1536개만 잘라 `data/chroma_1536`에 쓴다. `bot.py`가
    `store.vector`보다 먼저 호출해야 한다 — 순서를 바꾸면 옛 11GB가 RAM에
    올라온다. 자식 프로세스를 1코어에 묶고 SIGSTOP/SIGCONT로 2/3만 돌려
    `auto_pull.sh` CPU 워치독(90%×5분)을 피한다.
  - **실패 = 오늘 상태**: 어떤 오류든 새 폴더를 지우고 3072로 계속 돈다.
    2회 실패하면 `gave_up`으로 멈춘다. 상태는 `data/chroma_1536_state.json`.
    `.env VECTOR_INDEX=legacy` → 옛 인덱스 강제(롤백 스위치) — **2026-10-23
    옛 인덱스를 지운 뒤로는 쓰면 안 된다**: 켜면 3072 빈 인덱스로 시작한다.
  - `embed.py`는 **3072로 받아 직접 잘라 정규화**한다 — API의
    `output_dimensionality`가 아니라. 저장된 벡터와 똑같은 연산이어야 하고,
    그 옵션을 거부하는 백엔드에서도 깨지지 않는다. 차원은
    `chroma_migrate.active_dim()` 하나가 정한다; 두 곳이 어긋나면 Chroma가
    모든 add/query를 거부한다.
  - 옛 `data/chroma`(21GB)는 **2026-10-23 사용자 동의로 삭제됐다**(컨테이너가
    root로 만든 파일이라 `sudo rm -rf`로 지움, 여유 30G). 롤백 경로 없음 —
    문제가 생기면 `chroma_1536`을 쓰거나 재임베딩이 유일한 복구다.

- **로컬 리랭커는 꺼져 있다** (`LOCAL_RERANKER_ENABLED=0`, VM `.env`,
  2026-08-31). 코드 기본값은 여전히 `1`이라 `.env`가 이긴다. 켠 근거가
  **메모리뿐이었고 CPU를 아무도 안 쟀다** — 2 vCPU에서 CrossEncoder
  배치 하나가 **98.5초**(`Batches: 1/1 [01:38<00:00, 98.52s/it]`),
  검색 276초 경고의 정체이자, 두 코어를 다 먹어서 동시 ingest가 굶고
  포워딩 글이 1500초 타임아웃에 걸린 원인. `EMBED_BACKEND`가 BGE-M3를
  CPU 병목으로 이미 껐는데 **같은 계열 로컬 모델인 리랭커만 남아
  있었다.** 로컬 모델은 RAM이 아니라 **코어 수로 판단할 것.** 다시 켜려면
  그 머신에서 `model.predict` 벽시계 시간을 먼저 재라. 대체 경로는
  Gemini Flash-Lite 리랭크(검색당 ~₩1).
  **이미지에서 torch·sentence-transformers를 뺐다** (2026-12-23, owner OK):
  리랭커·BGE-M3를 다시 켜려면 env만으론 안 되고 빌드 인자
  `WITH_LOCAL_MODELS=1`(Dockerfile)로 다시 빌드해야 한다. 없으면 두 경로 모두
  import 실패 → Gemini 폴백(조용히 동작, 깨지지 않음).
- **URL 작업 동시성은 프로세스 전역** (`_URL_WORK_SEM`, `bot.py`).
  `_INGEST_SEM`은 **메시지**를 세지 그 안의 작업을 안 센다 — 예전엔
  메시지마다 4슬롯 세마포어를 새로 만들어서 메시지 3개면 문서
  파이프라인 12개가 동시에 돌았다(재시도 레인 포함 최대 19개). 짧은
  포워딩 글이 1500초 타임아웃에 걸린 이유. **코드 기본값 4 ≠ VM `.env` 8**
  (2026-08-31, 리랭커를 끄고 CPU가 15%로 떨어진 뒤 상향) — 코드만
  고치면 라이브 값은 안 바뀐다. 메모리가 8.95/11GB(81%)라 이 값을 더
  올리는 건 RSS를 먼저 보고 판단할 것.


- **2-character words reach FTS** (2026-12-24): the trigram index has no
  2-char terms, so 삼성/실적/AI/LG matched nothing. `meta._fts_query_expanded`
  expands them via a per-connection TEMP `fts5vocab` (no schema change, no
  write lock): Hangul → trigrams starting with it; Latin/digit → glued to
  Hangul (LG에너지) or whole word between separators (" ai "), never a bare
  prefix (aim/air). 200k-row bench: vocab 1–4ms, match ≤19ms. Known
  over-match: a Hangul word inside a longer one (이삼성).

Hybrid dense (Chroma) + keyword (FTS5) search, fused via **Reciprocal
Rank Fusion** (`_RRF_K = 60`, added 2026-08-09 replacing an ad-hoc
"0.4 × normalized-score" blend — RRF combines differently-scaled ranking
systems by rank position, no weight-tuning needed), then reranked
(local BGE cross-encoder, falling back to a Gemini Flash-Lite prompt
rerank), then **context-expanded**: each final chunk hit gets ~300 chars
spliced in from its immediately-adjacent chunk on each side
(`_expand_context`, bounded — NOT full neighboring chunks, to avoid
tripling prompt tokens per hit) so an answer isn't built from a slice
truncated mid-sentence/mid-table.

## Paper search sources (`src/agent/papersearch.py`, `papersources.py`)

`/search_papers` = 2–3 routed backends + every `papersources.py` backend
(Europe PMC, DOAJ, HAL, OpenAIRE, J-STAGE; CORE with `CORE_API_KEY`), owner
2026-12-30. Merged by RRF; the extras start 3 ranks lower and pass
`relevant()`, because they match loosely. Don't drop that filter. OSTI was
tried and dropped (loose OR, off-topic). OpenAlex already holds most of these
works, so a new general index adds ranking and abstracts rather than papers.
`OPENALEX_API_KEY` is optional here; Cloud Run's shared address got 429
without it.

## OCR backend (local worker pre-built, dormant)

**Owner tried the local OCR and found the quality poor (2026-11-07)** —
don't propose `local`/`hybrid` as a cost lever again unless the OCR
engine itself changes (e.g. a PaddleOCR v3.x upgrade); `gemini` stays.

`src/ingest/ocr_client.py` routes via `OCR_BACKEND` (default `gemini`).
`local` = every page through PaddleOCR `ocr-worker` (₩0/page, −10-20% on
charts); `hybrid` = PaddleOCR then Gemini Vision fallback if confidence
<0.8 or text <50 chars.
- Activate: `docker compose --profile ocr-local up -d ocr-worker` → set
  `.env OCR_BACKEND=hybrid` → `docker compose up -d --force-recreate bot`.
- Deactivate: `.env OCR_BACKEND=gemini` → `docker compose stop ocr-worker`
  → force-recreate bot.
- File queue `data/ocr_queue/` ↔ `data/ocr_results/` (atomic + heartbeat).
  PaddleOCR pin 2.7.3 (v3.x rewrite notes in `ocr-worker/worker.py`).
- Gemini-path Vision OCR calls are capped process-wide at
  `OCR_GLOBAL_CONCURRENCY` (default 6, see Auto-deploy section above) —
  don't remove that cap.

## MCP server (external AI clients — Claude Desktop/Copilot, 2026-07-29)

`src/mcp_server/server.py`, port 8083, Streamable HTTP. Exposes 7
read-only tools (`search_knowledge_base`, `list_wiki_topics`,
`get_wiki_page`, `search_notes`, `get_note`, `kg_query`,
`kg_top_entities`) over the RAG archive/wiki/notes/KG. Details + client
config example in `README.md`.

- **Deliberately no Chroma/semantic search** — `search_knowledge_base`/
  `search_notes` are FTS5/substring keyword-only. A second
  `chromadb.PersistentClient` in this process would ~double vector-index
  RAM (the bot already carries 4GB+ from it) on the shared VM — user
  chose keyword-only over that risk (2026-07-29). Don't silently add
  Chroma here without re-raising the RAM tradeoff first.
- **Auth**: single shared `MCP_TOKEN` (`.env`), checked as `Authorization:
  Bearer` by hand-rolled middleware — NOT FastMCP's built-in `auth=`/
  `token_verifier=` (that requires real OAuth resource-server metadata,
  `issuer_url`+`resource_server_url` mandatory; wrong tool for one shared
  secret). Empty `MCP_TOKEN` → server 503s every request, fail-closed.
- `mcp` pinned `>=1.29.0,<2.0.0` in `pyproject.toml` — 2.0.0 restructured
  the package (no `mcp.server.fastmcp.FastMCP` in the same shape) and is
  too new to trust yet. Don't bump past 2.0 without re-verifying the API.
- Every tool is `async def` wrapping its actual sqlite/file work in
  `asyncio.to_thread(...)` — FastMCP runs plain `def` tools directly on
  the event loop, so a slow sqlite call would otherwise stall the whole
  server for every concurrent client, not just the slow request.
- Read-only by design — never add a write/mutate tool here without
  explicit request (external agents calling this shouldn't be able to
  change the knowledge base, only query it). One caveat: `get_wiki_page`
  → `wiki.resolve_topic()` can save a topic alias as a side effect on a
  seed/CJK-translation match — the knowledge content itself never changes.

## Related repo you'll see referenced but should never need to touch

`higgack/second-brain-vault` (private) is the Obsidian vault this bot
syncs to. It is **not a code dependency of this repo** — no submodule, no
clone, no build/test relationship. It's pure output: auto-generated
markdown notes, nothing else.

- **Connection is two env vars only**, set in `.env` on the production VM
  (not present anywhere in this repo): `OBSIDIAN_VAULT_PATH` (a local
  directory path inside the bot container, e.g. `/data/vault`) and
  `OBSIDIAN_GIT_REMOTE` (a `https://x-access-token:<PAT>@github.com/
  higgack/second-brain-vault.git` URL).
- **Who writes to it**: `src/store/obsidian.py`. Every ingested doc gets
  rendered as one markdown file (YAML frontmatter + `## Summary` /
  `## Source` / `## Original`) under `SecondBrain/{Papers,Web,YouTube,
  Notes,Misc}/`, then the bot itself runs `git add` + `git commit` + `git
  push` directly against that repo in a background task (fire-and-forget —
  a slow/hung remote must never block ingest; there's a push-failure
  circuit breaker). The wiki batch job does the same via `commit_subtree`
  in `src/store/wiki.py` for its own pages.
- **What this means for you**: you will never need to clone, open, edit,
  lint, or review `second-brain-vault` to work on this repo. If you see
  unfamiliar auto-generated commits there (e.g. `"add: <title>"`), that's
  the bot's own automated sync, not a human or agent edit. If a task
  genuinely requires changing what gets written (frontmatter schema,
  folder layout), the code to change is `src/store/obsidian.py` /
  `src/store/wiki.py` in *this* repo — not the vault repo itself.

## Gemini backend = Vertex AI (since 2026-06-19, NOT AI Studio)

AI Studio's api_key path was excluded from the Free Trial credit (429'd
at ₩0); Vertex is Free-Trial-eligible (verified).

- All `genai.Client(...)` go through `config.make_genai_client()`.
  `GEMINI_BACKEND=vertex` → `Client(vertexai=True, project, location)`;
  `aistudio` = old key path. Don't regress the 7 call sites to inline
  `api_key=`. `config.py` still *defaults* `GEMINI_BACKEND` to
  `"aistudio"` when unset — always set it explicitly to `vertex` in any
  new `.env`/`.env.example`.
- VM `.env`: `GEMINI_BACKEND=vertex`,
  `VERTEX_PROJECT=gen-lang-client-0325676393`,
  `VERTEX_LOCATION=us-central1`. `GOOGLE_API_KEY` now optional.
- Auth = ADC, no key file: SA
  `722358979517-compute@developer.gserviceaccount.com` has
  `roles/aiplatform.user`, OAuth scope `cloud-platform`. Containers need
  `extra_hosts: metadata.google.internal:169.254.169.254` (custom
  `dns: 8.8.8.8` can't resolve it) on bot + forward-listener + dashboard.
- Models unchanged (flash-lite/flash/pro + gemini-embedding-001 3072-dim).
  Vertex price == AI Studio (cost.db stays accurate). web_search
  grounding (`types.GoogleSearch()`) works (~30s latency is normal).

## Billing = new-account Free Trial (~mid-Sept 2026)

Account `01A847-50A403-149C08` ("결제계정-2"), $300 / 90 days. Projects
`gen-lang-client-0325676393` (VM/bot/stock) + `gen-lang-client-0957886559`
(Gemini API) link to it → VM + network + Vertex all draw from it.

- Hard limit: $300 OR 90 days, whichever first; at ~₩10만/mo the 90-day
  clock (~mid-Sept 2026) wins. Then pay-as-you-go or services stop.
- **Owner's Console, read 2026-12-05 (replaces the 2026-10-18 STALE note):**
  Free Trial credit ₩407,626 with **₩273 left**; whether the account is
  upgraded to paid is still unknown — ask before reasoning about cost.
  That trial covered the VM only ~4 days of October (Oct E2 core-hours
  ≈ 1,442 / 7.83), so Nov's "+829%" is a billing switch, not a usage spike.
- **Nov 2026 bill ₩332,819**, all one project `gen-lang-client-0325676393`
  (this bot + stock bots on one line): Vertex ₩205,501 · Compute ₩124,128
  (E2 core+RAM ₩87,550 · 100 GiB pd-balanced ₩13,433 · snapshots
  202.7 GiB-mo ₩13,617) · network ₩2,905. Discounts ₩0 (no CUD; E2 gets no
  SUD). Implied FX ≈ ₩1,343/$ (`cost.py` uses 1,400).
- **`cost.db` covers well under half of Vertex** (Nov ₩79,722). Token
  reconciliation, Nov, cost.db vs bill:
  - Flash-Lite: 115.4M in / 24.6M out vs 117.5M / 26.7M. Matches.
  - Embeddings: 42.1M vs 87.7M. Most likely under-counted ×2.08: Vertex
    `embed_content` has no usage_metadata, so `embed.py` falls back to
    chars/4, which undercounts Korean. The real count is in
    `embeddings[i].statistics.token_count`. Not yet checked: whether the
    stock bots also embed. **Fixed 2026-12-05:** `embed.py` now records
    that count (one priced row per call). `cost.py` now uses FX 1,343 and
    a cached-input rate of 0.10, which is Vertex's 2.5 rate (it was 0.25).
  - **A Gemini timeout is final inside `complete_ex`** (2026-12-24, owner
    request): no resend, no fallback model — the abandoned request may be
    billed. It covers `TimeoutError` AND the SDK's own `ReadTimeout`
    (`GENAI_TIMEOUT_MS`, 300s — a caller with timeout=300 can hit either);
    `ConnectTimeout` still retries (never reached the server). Each one is
    booked by `cost.record_timeout` as an upper-bound estimate (`priced=2`,
    detail `…timeout_est`), inside the normal totals and daily budgets,
    shown on its own ⏱ line in /usage and /cost. Later retries are the
    callers': wiki queue (3 failed batches → /wiki_failed), ingest retry
    queue (once). Not covered: `agent.py`, OCR/STT, `embed.py`.
  - **Stage `summary_retry`** (2026-12-23) = the second summary call
    paid when the combined summary+metadata JSON fails. A reply whose
    summary text can be salvaged (`_salvage_summary`) no longer pays it;
    the log says which happened. Read its share in `/cost` before
    changing the combined prompt.
  - `calls.detail` (2026-12-05) splits a purpose into stages via
    `cost.stage()`: ingest → `ocr_page`, `ocr_image`, `video`, `summary`,
    `summary_meta`, `meta`, `embed`. Purposes are unchanged, so /cost and
    the budgets are unaffected. Rows before that date have `detail=''`.
  - **Audio input is priced at `audio_in`** (2026-12-23, flash $1.00 /
    flash-lite $0.30 per 1M vs text $0.30/$0.10): `record_resp` reads the
    AUDIO slice of `prompt_tokens_details`. `in_tokens` stays the real
    count, so token reconciliation against the bill is unaffected.
  - **Transcripts and search translations are cached in meta.db
    `ocr_cache`** (2026-12-23), prefixes `stt:` `yt:` `vid:` `vidf:` `tr:`
    (key includes the model). Empty or partial (「이 구간 처리 실패」)
    results are never cached. A new paid text→text step can reuse it.
  - Flash: 28.4M in / 8.4M out vs 123.9M / 20.0M. This is the gap. It
    includes 70M "Text Input (Long)" tokens, i.e. >200K-token prompts, and
    no path here sends those.
  - By subtraction, ~₩12만/mo of Vertex (~₩7.8만 Flash plus most of the
    ₩4만 in other SKUs) is the stock bots on the same project.
    `~/stock/TradingAgents` uses gemini-2.5-pro with thinking 4096, and
    flash. Inferred, not labelled (2026-12-05).
- RAM measured 2026-12-05: host 15 Gi, 4.0 Gi available, swap 1.9/2.0 Gi,
  bot 8.49/11 GiB → shrinking the VM's memory is not a cost lever.
- Balance/₩0-net proof is Console-only (billing → 보고서/크레딧). Budget
  alert recommended, not yet set.
- Don't chase another new account for fresh credits (dup card/phone
  detection, ToS risk; already did old→new once).

## VM right-sizing (2026-06-19)

**리전 이동(2026-06-30): 서울 → us-central1.** 새 VM `telegram-bot-usc`,
zone **`us-central1-b`** (a존 e2-standard-2 재고부족으로 b존), 새 고정 IP
**`136.115.27.77`**. Vertex와 같은 리전이라 egress↓ + 컴퓨트 ~25%↓.
gcloud 명령의 zone은 이제 `us-central1-b`.
**서울 잔재 정리 완료(2026-07-04):** 옛 VM `telegram-bot`·IP
`34.50.23.221`·서울발 스냅샷 7개·`weekly-regional`·`default-schedule-1`
정책 전부 삭제. 서울 리전 과금 0. 새 VM 백업 = `weekly-usc` 정책(주간)
+ 매일 GCS 백업(backup.py). 수동 베이스라인 `…-manual-20260704`는
2026-12-05 이전에 이미 없어졌다. 같은 날 주간 스냅샷이 3개(11-15·22·29,
각 47~55GB) 남아 있었다. 정책은 `maxRetentionDays: 10`인데 지난 것이
자동 삭제되지 않아, owner가 오래된 2개를 손으로 지웠다. 다시 쌓이는지는
목록으로 확인할 것.

`telegram-bot-usc` = **e2-highmem-2** (2 vCPU / 16 GB; 2026-07-05에
e2-standard-2/8GB에서 승급 — chroma HNSW가 임베딩을 전부 RAM에 들고
있어(354k청크≈4.4GB, 학습마다 증가) 8GB 박스가 93~95%에서 20~40분씩
스톨). Static IP `136.115.27.77` (구 `34.50.23.221`) survives stop/start.
bot `mem_limit: 11g` + `INGEST_SEM_CAPACITY=3` — **RAM은 늘었어도 2 vCPU
가 병렬 상한: 6으로 올렸다가 백로그 드레인 때 GIL 기아로 루프가 10분+
무음(2026-07-05, 재현 2026-08-04). 코어 추가 전엔 3 고정** (2026-08-21에
사용자 요청으로 4→3; 5~20MB 브로커 PDF 4개가 동시에 슬롯을 다 채우면서
RSS 9.2/11GB, CPU/heartbeat 워치독 재시작이 반복됐음. 대용량 PDF는
슬롯마다 자기 OCR 스레드 풀을 여는 탓에 4번째 슬롯의 실제 비용이
처리량의 1/4보다 훨씬 크다). **코드 기본값과 VM `.env`는 따로다** —
`.env`에 이 변수가 명시돼 있으면 그쪽이 이기므로 코드만 고치면 라이브
값은 안 바뀐다. `.env` 수정 후엔 `restart`가 아니라
`docker compose up -d --force-recreate bot` (env_file 재읽기). Dashboard refresh tick = 30s (15s until 2026-12-26, owner). Host SHARED with `~/stock` +
`~/stock-trade` (separate host-venv bots, also Vertex via
`GOOGLE_GENAI_USE_VERTEXAI=true`) — don't eat all RAM. Those aren't
`higgack/Thesis` (their `gemini_cache_manager.py:137` still passes
`api_key=` → 401, their own problem).

## Docker — service vs container names

`docker compose <verb> <SERVICE>` uses bare service; `docker
logs/rm/exec/inspect <CONTAINER>` uses full name:

| service | container |
|---|---|
| `bot` | `thesis-bot-1` |
| `forward-listener` | `thesis-forward-listener-1` |
| `dashboard` | `thesis-dashboard-1` |
| `mcp-server` | `thesis-mcp-server-1` |
| `telegram-bot-api` (profile local-api) | `thesis-telegram-bot-api-1` |

## Cost defaults (don't change without asking)

`SUMMARY_MODEL=gemini-2.5-flash-lite` · `ANSWER_MODEL=gemini-2.5-flash` ·
`YOUTUBE_STT_MODEL` = ANSWER_MODEL (Flash-Lite was tried 2026-12-30 and
undone the same day, owner: quality; don't re-propose it) ·
`DEEP_MODEL=gemini-2.5-pro` · `EMBED_MODEL=gemini-embedding-001` (1536-dim
truncation since 2026-10-21, see Retrieval) ·
`EMBED_BACKEND=gemini` (BGE-M3 path disabled — CPU bottleneck caused
flood-bans) · `CHUNK_TOKENS=1000` `CHUNK_OVERLAP=150` · `TOP_K=10` ·
OCR `DPI=100` `SPARSE_THRESHOLD=800` `PROBE_PAGES=3` `PROBE_MIN_TEXT=300` ·
`OCR_AUTO_CAP=0` (RAG ingest: a text-sparse PDF gets NO auto-OCR, it asks
with the OCR-extend prompt — owner's call 2026-05; VM `.env` does not set
it, checked 2026-12-24) · `NOTES_OCR_CAP=7` (notes PDF triage: up to 7
OCR'd pages per file). This line said `AUTO_CAP=7` until 2026-12-24: the 7
was the notes cap, reached through a `getattr` fallback on a name loaders
never had, and the RAG knob was 0 all along.

**Notes, wiki rewrites, translations, KG and Q&A answers run on the owner's Claude subscription**
(2026-12-24, owner: "난 지금 옮기고 싶어", Pro plan with unused quota;
separately billed API keys were refused). `src/llm/claude_sub.py` runs
`claude -p` once and falls back to Gemini on any failure, so
`ANSWER_MODEL` above is still what they cost when Claude is unavailable.
- Token `CLAUDE_CODE_OAUTH_TOKEN` in the VM `.env` (same one as
  `~/stock/.env`, one shared quota: Stock's briefs use it too); CLI =
  the host's `~/.local/share/claude`, mounted read-only. No token = Gemini.
  `CLAUDE_SUB_ENABLED=0` turns it off. Default model Sonnet 5.6.
- Never pass `ANTHROPIC_API_KEY` to that child (billed before the plan) and
  never use `--bare` (ignores the plan login).
- Quota spent → 30-min pause on Gemini, silent. Token refused → 6h pause +
  one actionable alert (hourly job). Calls are booked at ₩0 under
  `claude-*`, so the wiki ₩ cap no longer limits rewrites Claude does.
- **Q&A answers too** (owner 2026-12-24, for quality; Q&A cost was ~₩25/mo):
  Gemini still picks and runs the tools, then `agent._claude_answer` writes
  the final text from the tool results. Gemini's own text is kept as the
  fallback, so don't remove that step to save time. Model = **Opus 5.6**
  (`CLAUDE_SUB_ANSWER_MODEL`, owner same day; notes/wiki stay on Sonnet), then
  Sonnet when Opus is refused; quota pauses are per model. Own slot (`_ANSWER_SLOT`), ≤240s, inside the
  bot's 600s guard.
- **/deep and an approved Pro run too** (owner 2026-12-26): tools are
  picked on Flash, Opus writes at effort `high` (≤330s), Gemini Pro only
  when Claude gives nothing. The「Pro ~₩150?」question is asked only while
  Claude is unavailable, since otherwise there is nothing to pay.
- **Translations and paper/patent keywords** (same day): Sonnet, effort
  `low`, own slots (`_LIVE_SLOTS`), short limits because someone waits.
- **KG extraction in bundles** (same day, `agent/kg_batch.py`): ingest only
  queues the doc id (`data/kg_queue.db`); job `kg_batch` (3 min) sends 10
  docs per Sonnet call, a part-full bundle after 15 min, and skips a turn
  when notes/wiki hold both slots. Docs Claude did not deliver go to the
  one-doc Flash-Lite call under `KG_DAILY_BUDGET_KRW`. Off switch:
  `KG_CLAUDE_BATCH=0`. One call per doc would be ~800 calls a day, so
  don't unbundle it. The Alpha page's「추출 모델」check compares edges per
  doc before/after, because a model change moves mention counts by itself.
  `kg_backfill` stays on Gemini.
- Embeddings and ingest summaries stay on Gemini (no Claude embedding
  model; summaries are far too much text for a plan).

**Reviewed 2026-11-08, owner kept everything as is.** 7-day `/cost` (first
run listing every purpose): ₩16,604 = ingest ₩7,001 (₩1/doc) · wiki
₩4,240 (flash, ₩23/call) · notes ₩3,645 (flash, ₩36/note) · KG ₩1,598
(₩228/day of a ₩2,000 cap) · rest ₩120; ~₩7.1만/month. Offered wiki
and/or notes → flash-lite (`WIKI_MERGE_MODEL` via `.env`, est. −₩1.4만 /
−₩1.2만 a month); owner declined both. Don't re-propose unless the
monthly total or that split moves materially.
**Re-raised 2026-12-05, after the trial credit ran out.** Wiki →
flash-lite was not taken. Instead the wiki rewrite-frequency fix went in
(see Wiki system). Notes → flash-lite (Nov ₩21,638, est. −₩1.6만/mo) was
declined again, as were a VM 1-year CUD and pruning ingest channels.

## Backlog (not active until the user asks)

- **Wiki 팩트 테이블 (Phase 2)**: extract atomic facts to a `wiki_facts`
  SQLite table `(topic, claim_text, source_doc_id, date, confidence)`;
  page becomes a rendered view → no info loss + DB-query contradiction
  detection. ~₩2/doc (Flash-Lite). Start only if append proves
  insufficient for information preservation.
- **CodeGraph trial**: when `src/bot.py` hits ~17k lines, trial
  `npx @colbymchenry/codegraph` to cut exploration token cost. Low
  impact (cost is dominated by bot.py size + conversation length, not
  multi-file exploration). Compare token use before/after to decide.
  - **The old ~15k trigger fired on 2026-09-11** (15,076 lines) and the
    owner's call was to move it, not to run the trial: the note's own
    "low impact" reasoning still holds, because a codebase-index tool
    cuts MULTI-FILE exploration and this repo's cost is one very large
    FILE. Re-armed at 17k so the question comes back rather than
    disappearing. `preflight.sh` section 9 reads this threshold out of
    this line, so changing the number here is all it takes.
  - Growth measured the same day, for whoever decides next: 14,179
    (2 months) → 14,412 (1 month) → 14,729 (2 weeks) → 15,076. About
    +350 lines a fortnight and accelerating; ~17k lands around
    2026-12 at that rate.
- **bot.py command-routing refactor** (CowAgent-inspired, 2026-08-09
  review, not urgent/not now): if the ad hoc if/elif command dispatch in
  `bot.py` ever gets refactored, a priority-ordered handler-chain with
  explicit CONTINUE/BREAK semantics (à la chatgpt-on-wechat/CowAgent's
  plugin system) is a cleaner shape than what's there — noted for later,
  not a reason to touch working code now.
  - **This, not the CodeGraph trial, is the lever on bot.py's size**, and
    the owner said so explicitly on 2026-09-11 ("A + 나중에 C") while
    re-arming the trigger above. Still deferred: splitting a 15k-line
    file that is in production every minute is not a thing to start
    alongside an incident. When it does get picked up, the growth
    numbers recorded under the CodeGraph entry are the input.
