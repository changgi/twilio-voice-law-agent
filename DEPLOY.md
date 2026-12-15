# 배포 가이드 (Deployment)

두 조각이 필요합니다. ① 이 앱을 돌릴 **공개 HTTPS/WSS 주소**, ② 그 주소를 가리키는 **Twilio 번호**.

## 0. 준비물

| 항목 | 어디서 | 메모 |
|---|---|---|
| Twilio 계정 | https://www.twilio.com/try-twilio | **체험 계정은 ConversationRelay 불가** |
| Twilio 프로모션 코드 $25 | 대회 등록 후 공식 안내(공식 규칙 「Twilio Promo Codes」) | 등록자 1인 1회 |
| Twilio 번호 | Console → Phone Numbers → Buy a number | 한국 발신/수신 요건은 콘솔에서 확인. 미국 번호가 가장 간단 |
| 호스팅 | Render / Fly.io / Railway / 자체 서버 | WebSocket 지원 필요(Vercel 서버리스는 부적합) |

비용 어림: 번호 **약 $1.15/월**, 통화 분당 **$0.0085**(ConversationRelay) + STT/TTS 사용료.
프로모션 $25로 시연 분량은 충분합니다.

## 1. Render (가장 간단)

1. 이 저장소를 GitHub에 올린 뒤 Render → **New → Web Service** → 저장소 선택.
2. Render가 `render.yaml`을 읽습니다. 아니면 수동 설정:
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - Health check path: `/health`
3. 환경변수: `PUBLIC_BASE_URL`(예: `https://voice-aml.onrender.com`), `TWILIO_AUTH_TOKEN`,
   `REQUIRE_SIGNATURE=true`, (아웃바운드 쓰면) `TWILIO_ACCOUNT_SID`·`TWILIO_FROM_NUMBER`·`TRIGGER_PASSWORD`.
4. 배포 후 `https://<host>/health` 확인 → `ws_url`이 `wss://<host>/ws`인지 확인.

## 2. Fly.io

```bash
fly launch --no-deploy        # fly.toml 사용
fly secrets set PUBLIC_BASE_URL=https://<app>.fly.dev TWILIO_AUTH_TOKEN=... REQUIRE_SIGNATURE=true
fly deploy
```

`fly.toml`은 8080 포트, health check `/health`로 맞춰 두었습니다.

## 3. 로컬 + 터널 (개발)

```bash
uvicorn app.main:app --port 8000
ngrok http 8000
# 예: https://1a2b3c.ngrok.app
export PUBLIC_BASE_URL=https://1a2b3c.ngrok.app
```

`PUBLIC_BASE_URL`을 바꾼 뒤에는 **프로세스를 재시작**해야 TwiML의 `wss://` 주소가 바뀝니다.

## 4. Twilio 콘솔 설정

1. Phone Numbers → 구매한 번호 클릭 → **Voice Configuration**
2. "A call comes in" = **Webhook**, URL `https://<host>/twiml`, HTTP **POST**
3. (선택) "Call status changes"는 비워 둡니다.
4. 전화를 걸어 인사말이 들리면 연결 성공.
5. 통화 로그: Console → Monitor → Calls → 해당 통화 → **Debugger**에서 6410x 오류 확인.

### 자주 나는 오류

| 증상 | 원인 | 조치 |
|---|---|---|
| 64102 Unable to connect to WebSocket | `PUBLIC_BASE_URL`이 http이거나 wss 경로 오타 | `https`로 설정, `/health`의 `ws_url` 확인 |
| 64101 Invalid parameter | `voice`가 `language`와 불일치 | `TTS_VOICE`를 한국어 보이스로 |
| 64106 Invalid argument | 지원하지 않는 언어/보이스 조합 | Twilio 지원 보이스 목록에서 선택 |
| 64107 Invalid message | (이 앱은 해당 없음) — 프로토콜 검증 테스트 통과 | `pytest tests/test_protocol.py` |
| 64110 Account opted out | ConversationRelay 미가입 | 계정에서 기능 활성/약관 동의 |
| 무음 | 마이크 입력 없음 → 침묵 타이머만 동작 | 정상 동작(8초 뒤 "계속 계시나요?") |

## 5. 심사자용 접속 제공

- **전화번호**: 제출 폼의 "phone number" 칸에 `+1 ...` 기재.
- **아웃바운드 트리거**(번호 없이 심사자가 전화를 받는 방식):

```bash
curl -X POST https://<host>/api/call \
  -H 'Content-Type: application/json' \
  -H 'X-Trigger-Password: <TRIGGER_PASSWORD>' \
  -d '{"to":"+821012345678"}'
```

응답: `{"ok":true,"sid":"CA...","status":"queued"}`. 제출 폼에는 URL·비밀번호·사용법을 함께 적습니다.
(대회 규칙상 로그인 벽 뒤에 있으면 자격증명을 제공하면 됩니다.)

## 6. 운영 체크

- `/health` 200, `/stats`에서 `first_token_ms_p50`이 1,000ms 이하인지 확인.
- 동시 통화: 단일 워커로 충분(각 통화는 독립 WebSocket). 워커를 늘리면 재연결 세션이
  다른 워커로 갈 수 있으므로, 다중 워커에서는 `SessionStore`를 Redis 등으로 옮기세요(현재는 메모리).
- 로그: uvicorn 액세스 로그에 통화 파라미터가 찍힐 수 있으니 프록시에서 마스킹하거나 레벨을 낮추세요.
