# 20MB 넘는 영상 처리용 GCS 버킷 (2026-12-13)

20MB가 넘는 텔레그램 영상은 Gemini에 직접 담아 보낼 수 없다(인라인 요청 한도).
그래서 VM이 영상을 이 버킷에 올리고, Vertex에는 `gs://` 주소만 넘기고, 처리가
끝나면 바로 지운다. 지우기가 실패해도 1일 자동 삭제 규칙이 안전망이다.

- 코드: `loaders._transcribe_video_file` (업로드 → 15분 구간별 호출 → 삭제)
- 한도: 2000MB(로컬 Bot API) · `VIDEO_MAX_MIN`(기본 60분) · 구간 `VIDEO_SEGMENT_MIN`(기본 15분)
- `VIDEO_BUCKET` 미설정 → 지금까지처럼 20MB 한도 (배포해도 안전, 셋업 후 활성)
- 백업 버킷과 따로 두는 이유: 백업 버킷은 서울 리전으로 만들게 되어 있고(`docs/backup.md`),
  VM·Vertex는 us-central1이다. 같은 리전이어야 전송비가 없고 빠르다.

## 1회 셋업 (VM에서, 복붙)

**⓪ 변수 (그대로 복붙):**
```
BUCKET=gen-lang-client-0325676393-thesis-video
SA=722358979517-compute@developer.gserviceaccount.com
VERTEX_AGENT=service-722358979517@gcp-sa-aiplatform.iam.gserviceaccount.com
```
출력 없음이 정상.

**① 버킷 생성 (VM·Vertex와 같은 리전):**
```
gcloud storage buckets create gs://$BUCKET --location=us-central1 --uniform-bucket-level-access
```
예상: `Creating gs://gen-lang-client-0325676393-thesis-video/...` 후 에러 없음.
- `409 ... already exists` / `not available` → 이름이 전역 중복. ⓪의 `BUCKET=` 끝에 `-2`를 붙여 다시.

**② 봇이 올리고 지울 권한:**
```
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member="serviceAccount:$SA" --role="roles/storage.objectAdmin"
```
예상: `bindings:` 로 시작하는 정책이 출력됨.

**③ Vertex가 읽을 권한:**
```
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member="serviceAccount:$VERTEX_AGENT" --role="roles/storage.objectViewer"
```
예상: ②와 같은 형태 출력.
- `does not exist` 오류 → Vertex 서비스 에이전트가 아직 없다는 뜻. 이 단계는 건너뛰고 ⑥에서
  실패하면 알려줘(같은 프로젝트라 권한이 이미 있을 수도 있다 — 미검증).

**④ 1일 지난 파일 자동 삭제 (안전망):**
```
printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":1}}]}' > /tmp/video_lc.json
gcloud storage buckets update gs://$BUCKET --lifecycle-file=/tmp/video_lc.json
```
예상: `Updating gs://.../...completed`.

**⑤ `.env`에 등록 + 봇 재생성** (env_file 재읽기엔 restart가 아니라 force-recreate):
```
cd ~/Thesis
grep -q '^VIDEO_BUCKET=' .env && sed -i "s|^VIDEO_BUCKET=.*|VIDEO_BUCKET=$BUCKET|" .env || echo "VIDEO_BUCKET=$BUCKET" >> .env
grep '^VIDEO_BUCKET=' .env
docker compose up -d --force-recreate bot
```
예상: `VIDEO_BUCKET=gen-lang-client-0325676393-thesis-video` 한 줄, 이어서 `Container thesis-bot-1 Started`.
- 되돌리기: `sed -i '/^VIDEO_BUCKET=/d' .env` 후 같은 force-recreate → 20MB 한도로 복귀.

**⑥ 확인:** 20MB 넘는 짧은 영상(1~3분)을 봇에 올린다. 학습 완료 메시지가 오면 성공.
그 뒤 버킷이 비어 있는지:
```
gcloud storage ls gs://$BUCKET/tmp/video/
```
정상: 아무것도 안 나옴(또는 `One or more URLs matched no objects`).
- 실패 메시지가 오면 로그:
  ```
  docker logs thesis-bot-1 --since 10m 2>&1 | grep -i "video"
  ```
  `403`/`PERMISSION_DENIED`가 보이면 ②·③ 권한 문제(반영에 1~2분 걸리니 한 번 더 시도).
