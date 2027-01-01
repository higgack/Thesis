# 최근 인계 — 금융 분석과 프로젝트 스킬

## Google Deep Research 스킬 — Copilot 작업 (2027-01-02)

Google Gemini DemoLab의 `deep-research` 스킬을 프로젝트 에이전트 스킬로
추가했다. 고정 출처 커밋은
`google-gemini/demolab` `19edd061dae1c4d792928177b7b8a16f0de8e7b6`이다.
이 스킬은 복잡한 연구 질문을 여러 조사 축으로 나누고, 1차 자료를 확인하며,
충돌·누락을 남겨 보고서를 합성하는 절차를 제공한다. Apache-2.0 라이선스 원문을
함께 보존했다.

이 저장소의 기존 연구 도구와 중복을 줄이기 위해 외부 전송과 비밀 접근을
금지하는 프로젝트 안전 지침을 추가했다. 유료 서비스 호출·기존 파일 덮어쓰기·
Compass 앱 자체 수정은 이 스킬 설치만으로 허용되지 않는다.
`research-visuals`는 보고서 시각화가 실제로 필요한 경우에만 별도 검토한다.
스킬 인식과 실제 연구 응답 품질은 배포 후 별도로 검증해야 한다.

## 연구 스킬 추가 — Copilot 작업 (2027-01-02)

사용자가 요청한 14개를 검토해 다음 9개를 프로젝트 에이전트 스킬로
추가했다. **봇의 논문 검색 기능을 새로 구현한 것은 아니다.**
개인 Claude 대화에 직접 전달하거나 읽음을 확인하지 못했으며, 이 인계는
해당 작업 트리가 반영된 저장소를 읽을 때 보인다.

| 스킬 | 출처 고정 커밋 |
|---|---|
| `literature-review`, `citation-management`, `hypothesis-generation`, `exploratory-data-analysis`, `peer-review`, `scientific-critical-thinking`, `scientific-brainstorming`, `paper-lookup` | `K-Dense-AI/scientific-agent-skills` `cf1d86a151032053f89089b79f24642240b754cb` |
| `deepread` | `alirezarezvani/claude-skills` `7c0ac67af0f9f4043685519f9913c84b31fc658e` |

모두 MIT 라이선스 원문을 포함한다. 설치 도구의 출처 메타데이터 외에
8개 K-Dense 스킬의 `SKILL.md`에 프로젝트 안전 규칙을 추가했고,
`paper-lookup`의 `.env` 읽기 지침을 제거했다. 원본 파일은 수정 전에 고정
버전과 대조했다. 비밀·미공개 연구·코드를 외부에 보내지 않고, 유료
서비스와 추가 패키지를 자동 설치·호출하지 않는다. 기존 파일 덮어쓰기는
소유자 확인 없이 하지 않는다. 검색·인용 확인은 공개 검색어와 해당 API
접근이 필요하다. 문헌 리뷰의 Parallel/OpenRouter와 별도 생성 기능은
사용하지 않았다. 전체 보안 감사·실제 연구 산출물·개인 Claude에서의
스킬 인식은 미검증이다.

나머지 다섯 개는 보류했다. `academic-paper`·`academic-pipeline`은
CC BY-NC 4.0의 비상업 제한과 복잡한 구성 때문에 사용 범위 확인이
필요하다. `book-to-skill`은 원문의 이용 권한과 외부 검색 경로를,
`notebooklm-py`는 Google 계정 인증과 외부 업로드를 검토해야 한다.
`academic-plotting`은 일부 그림 생성에 외부 Gemini와 별도 의존성이
필요해 보류했다. 공개 논문 검색은 기존 도구를 우선 활용한다.

## 스킬 추가 검토 — Copilot 작업

개인 Claude의 한도로 중단된 같은 요청을 이어받아 남은 17개 후보를
재검토하고 프로젝트 스킬 2개를 추가했다. 개인 Claude에게 직접 전달하거나
읽음을 확인한 것은 아니다. 별도 기기에서는 이 변경이 반영된 저장소를 읽어야 한다.

| 스킬 | 출처 고정 커밋 | 용도와 주의 |
|---|---|---|
| `article-writing` | `affaan-m/ECC` `d2ea884e813acaef74362f09a53f4a5d6626ecdd` | 제공된 자료를 바탕으로 장문 작성. 특정 문체를 요청하면 원본이 별도 `brand-voice` 스킬을 요구하나 여기에는 설치하지 않았다. 한국어 결과는 미검증. |
| `pptx-posters` | `K-Dense-AI/scientific-agent-skills` `cf1d86a151032053f89089b79f24642240b754cb` | 작성자가 승인한 로컬 자료로 편집 가능한 연구 포스터 생성. 사용 시 Python 3.10+·uv와 원본에 명시된 고정 버전 패키지가 필요하며, 설치·실제 생성은 하지 않았다. 저자·인쇄·접근성 검토는 사람이 해야 한다. |

두 스킬의 MIT 라이선스와 고정 버전을 보존했다. 설치 도구가 `SKILL.md`
앞부분에 출처 메타데이터를 추가했으며 본문은 원본과 대조했다. 포스터
스크립트는 파일·프로세스·네트워크 관련 주요 동작과 문법을 점검했지만
전체 보안 감사나 실제 포스터 생성, Claude의 스킬 인식은 미검증이다.
원본의 도구 권한 표시는 상위 보안 규칙과 사용자 승인 기준을 바꾸지 않는다.
논문 인용도 실제 기여와 출처를 확인한 뒤 처리한다.

나머지 15개는 보류했다. `understand*`는 플러그인 빌드와 추가 비용,
OfficeCLI 세 종류는 별도 프로그램, `scientific-slides`는 외부 서비스,
`ai-visibility`·`competitor-gap`은 외부 계정이나 자료가 필요하다.
`agent-cost-report`는 개인 Claude 대화 기록을 다루고 API 추정 단가가
구독 비용과 다를 수 있다. `write`는 중국어·영어 중심이며, SEO·마케팅
두 후보는 현재 목적과의 관련성이 낮다. `prompt-engineering`은 근거 없는
수치와 추론 공개 유도 때문에 제외했다. 외부 스킬은 참고일 뿐 저장소와
상위 규칙을 덮어쓰지 못한다.

## 스킬 설치 — Copilot 작업

개인 Claude의 사용량 한도로 중단된 스킬 검토를 Copilot이 이어받아 현재
작업 트리의 `.claude/skills/`에 프로젝트 스킬을 설치했다. 개인 Claude의
대화에 직접 전달하거나 읽음을 확인한 것은 아니다. **미커밋 작업 트리만으로는
다른 기기·별도 작업 트리에 자동 전달되지 않는다.** Git 이력과 실제 파일을
확인한 뒤 이어서 작업한다.

| 순서 | 스킬 | 출처 고정 커밋 |
|---|---|---|
| 1–2 | `pdf`, `xlsx` | `anthropics/skills` `719bc4d770751e89b8937629f83a2f87bcdef070` |
| 3 | `porters-five-forces` | `phuryn/pm-skills` `9af7bfd0bc47fdad43c2eaa7a43cd13918e7aaef` |
| 4 | `agent-security-hardening` | `affaan-m/ECC` `d2ea884e813acaef74362f09a53f4a5d6626ecdd` |
| 5–6 | `thesis-advisor`, `business-report` | `genspark-ai/genoffice` `bee95dc63fa643bc4962975a9fde153b3fd2f2aa` |
| 조건부 | `mcp-builder` | `anthropics/skills` `719bc4d770751e89b8937629f83a2f87bcdef070` |

MCP 빌더는 기존 Python MCP 서버 유지보수 참고용이다. 외부 평가 스크립트는
Anthropic API를 호출하므로 실행하거나 자료를 외부에 보내지 않았다. 저장소
MCP는 읽기 전용이며 쓰기 도구와 Chroma는 사전 승인 없이 추가하지 않는다.
PDF·엑셀 스크립트와 LibreOffice·기타 의존성은 실행하거나 설치하지 않았다.
설치 전 스킬 지침과 스크립트의 주요 동작을 점검했지만 전체 보안 감사나 실제
문서 생성·Claude의 인식은 미검증이다. 외부 스킬은 참고 지침일 뿐 저장소와
상위 규칙을 덮어쓰지 못한다. `pdf`·`xlsx`는 기존 문서 변환 스킬과 겹치므로
기존 필수 변환 절차를 우선 지킨다. `agent-security-hardening`의 64자 예시
제한은 이 저장소의 요구사항으로 검증된 것이 아니다.

`prompt-engineering`은 근거 없는 성능 수치와 추론 공개 유도, 기존 지침과의
중복 때문에 보류했다. `understand*`는 플러그인 빌드·비용, OfficeCLI 계열은
별도 프로그램, 일부 슬라이드 도구는 외부 서비스가 필요해 설치하지 않았다.
사용 시 해당 의존성과 데이터 전송 여부를 먼저 확인한다.

## 금융 분석 — 2027-01-02

사용자가 Claude 개인 구독 한도 소진으로 중단된 금융 분석 요청을 Copilot에
맡겼다. X 게시글의 Anthropic 금융 스킬·GS Quant·Vibe-Trading·EdgarTools·
AKShare를 검토했다. DCF 원본 지침의 순부채 WACC 비중은 그대로 쓰지 않는다.
Copilot이 `/finance`와 대시보드 금융검증에 **수동 입력** 기반 DCF·포트폴리오
위험 계산·백테스트 원장 부분 감사를 구현했다. 이어서 EdgarTools의 명시적
SEC EDGAR 조회, PyPortfolioOpt의 포트폴리오 최적화, QuantStats의 제출 수익률
핵심 지표, DuckDB의 메모리 시계열 집계를 적용했다. 이들 중 SEC 조회만 외부
접속을 수행하며 ticker/form/identity를 명시해야 한다.
자동 재무 추출 전면화, Excel 생성, 전략 실행·완전한 백테스트 검증은 포함하지
않는다. 원문 대조·실제 금융자료 검증 없이 결과를 투자 판단에 쓰지 않는다.
현재 변경은 커밋·배포 완료가 아니라 작업 트리에 반영된 상태다. 사용자 확인
없이 중복 구현하거나 미완성 작업을 완료로 간주하지 않는다.

# 세션 핸드오프 — 2026-06-04

이 문서는 직전 작업 세션의 맥락을 다음 세션으로 넘기기 위한 요약이다.
**코드 변경은 전부 git에 push 완료** (브랜치 `claude/personal-rag-knowledge-base-sLSvV`).
이 문서는 "무엇을 왜 했는지"만 담는다 — 코드 자체는 repo가 이미 갖고 있다.

읽는 순서: `CLAUDE.md`(standing 규칙, 최우선) → 이 문서 → 필요 시 `git log`.

---

## 이번 세션에서 끝낸 일 (커밋순, 최신 위)

| 커밋 | 내용 | 한 줄 이유 |
|---|---|---|
| 751dd1c | **CPU 100% 24/7 버그 수정** | 대시보드 regenerate가 60초마다 카드 source마다 `meta.search_title` LIKE 풀스캔(N+1) → 워커 스레드 1코어 영구 점유. `title_url_map()` 1회 스캔 + dict 조회로 교체. py-spy로 범인 확정. |
| 05b404a | `(빈 결과:…)` 노이즈 억제 | URL 없고 80자 미만인 짧은 알림이 창고로 흘러들어오면 학습거리 0 → 빈 결과 메시지만 남던 것. 이제 조용히 skip. |
| b477f3b | 링크 "전체 학습" 병렬화 | 순차 ingest라 N개면 N×수분, 침묵 → "안 되는 듯". 4-wide gather + 시작 알림. |
| df45e89 | yt-dlp 알림 문구 수정 | 실패 원인이 nightly가 아니라 **GCP IP 차단**("not a bot")인 경우가 흔함 → 재배포 무의미. 문구를 IP차단 우선으로. |
| 7df53ba | insidertracking 제목필터 forward | "미국 레딧 게시물 분석" 글만 원본 forward, 나머지 drop. `_TITLE_FILTER_CHANNELS`. |
| 80fb34c | FORWARD_TARGET `-100<id>` resolve | 창고 비공개 전환 위해 username→chat_id로 바꿨더니 listener가 못 찾음. PeerChannel wrap 추가. |
| 8cf406f | **scripts/preflight.sh 추가** | push 전 자동 검증(AST/F821/help cap/handler). 만들다가 `cmd_youtube_restub_rescan`의 `_html` 미import latent 버그도 잡아 고침. |
| 3d7d4e0 | get_entities_text() | digest 본문 emoji(UTF-16 surrogate)로 라벨 offset 깨져 "3.", "MTB M"처럼 잘림. |
| b638f9c | 대시보드 월별 접기 | day-section을 month-section으로 감쌈. |
| 2c47bd1 | yt-dlp health 의미 재정의 | "자막 없는 영상"을 yt-dlp 실패로 카운트하던 것 → extract_info 성공이면 healthy. 가짜 100% 알림 원인. |
| e302097 | notify_acks 메시지 갱신 | 코드 알림 문구 바꿔도 ack store에 옛 문구 박제돼 계속 나가던 것. message 바뀌면 갱신. |
| (그 외) | getfeed/benineb9 URL-only 통합, 제목 prefix+og:title, placeholder 제목 복구, PDF 파일명 우선 등 | git log 참조 |

---

## 진행 중 / 미해결 (다음 세션이 알아야 할 것)

1. **VM 다운사이즈** — 사용자가 직접 진행함("내가 했어"). CPU 버그 수정 후 안전해져서 n2-standard-4 → n2-standard-2 가능. 이미 처리됨, 추가 작업 불필요.

2. **Gemini 결제** — 선불 크레딧 0 소진으로 429 발생했었음. 사용자가 ₩충전 + **자동충전 ₩10만** 설정함. 해결됨.

3. **GCP Gemini 청구 갭** — 전체 청구 ₩257K vs thesis 몫 ₩87.5K. 나머지 ₩127K는 thesis 밖 워크로드(stock/standardview 등) 또는 다른 SA. thesis 책임 아님. 추적은 NOAH(다른 채널) 담당.

4. **YouTube ingest** — GCP IP가 YouTube에 "not a bot" 차단당함(구조적). yt-dlp/Deno/nightly는 정상. 코드로 못 고침 — 며칠 단위로 자동 해제되거나, 중요 영상은 자막 수동 복붙. 알림 문구는 df45e89로 정확해짐.

---

## 비용/리소스 실측 스냅샷 (2026-06-04)

- Gemini: **₩87,571/월** (flash-lite 74% · embed 20% · flash 4% · pro 2%) · ingest가 95.6%
- bot RSS: 4.3GB / VM 16GB · CPU: **버그 수정 후 idle ~10%** (이전 100% 고정)
- Chroma 청크: **226,194** (BM25는 50k 게이트로 비활성)
- 디스크: 73% (BGE-M3 미사용 캐시 삭제로 회수)
- 스레드: 32개(정상, 누수 아님)

---

## 작업 규칙 리마인더 (CLAUDE.md에 상세, 여기 핵심만)

- **커밋/푸시는 트리거 단어**("푸시"/"커밋"/"배포" 등)가 사용자 최신 메시지에 있을 때만. 이전 허락 이월 안 됨.
- **push 전 `bash scripts/preflight.sh`** 돌릴 것 (이번 세션에 추가됨).
- `_HELP_TEXT` ≤ 4000자. 명령 추가/모델 변경 시 help + 가이드 상수 4종 같이 갱신.
- 자동 포워드 채널 모드: digest expand / PLAIN strip / PLAIN full / URL-only / **title-filter**(신규) / drop.
- 브랜치: `claude/personal-rag-knowledge-base-sLSvV`. PR #1 존재.

---

## 다음 세션 시작 방법

1. 이 repo(`~/Thesis`)에서 새 세션 시작 → CLAUDE.md 자동 로드
2. 이 문서(`HANDOFF.md`) 읽으라고 한 줄 지시
3. 끝. 대화 히스토리는 안 가져와도 됨 (코드는 git, 맥락은 이 문서).
