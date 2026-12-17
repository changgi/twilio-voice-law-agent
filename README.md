# 통화 감독관 · Voice AML Desk

> 의심스러운 거래를 **전화 한 통, 90초**로 1차 판단합니다.
> 근거 조문을 정확히 인용하고, 통화 중 나온 개인정보는 **즉시 마스킹**하며, **원문은 0바이트**로 남깁니다.

Twilio Voice AI Hackathon (Track 1: The Voice AI Agent) 출품작입니다.
Twilio **ConversationRelay**가 음성(STT·TTS·턴테이킹·끼어들기)을 맡고, 이 서비스는 "무엇을 말할지"만 결정합니다.

**지금 바로 시험해 볼 수 있습니다** — 전화 **+1 650 252 2401** (미국 로컬 번호, 24시간)
또는 브라우저에서 https://twilio-voice-law-agent.onrender.com/simulator (번호·로그인 없이 같은 에이전트와 대화)
데모 영상: `demo-call-4/call4_desk_demo.mp4` (실제 PSTN 3통 발췌 · 2분 26초 · 같은 통화의 판정 화면)
통화 중 판정이 어떻게 나오는지 보고 싶다면 https://twilio-voice-law-agent.onrender.com/desk (실시간 판정 데스크 — 걸려온 통화의 발화·판정·조문·마스킹 카운터가 그 자리에서 흐릅니다)

| | |
|---|---|
| 트랙 | Track 1 — The Voice AI Agent |
| 대회 | Twilio Voice AI Hackathon (`twilio.devpost.com`) |
| 마감 | 2026-12-01 09:00 PT ~ **2027-01-25 17:00 PT (= 2027-01-26 10:00 KST)** |
| 사용 API | Twilio ConversationRelay (WebSocket), TwiML `<Connect><ConversationRelay>` |
| 언어 | 한국어 우선, 영어 통화 자동 전환 |
| 지식 근거 | 7개 법령 · 45개 조문 (국가법령정보센터 원문) |
| 테스트 | `pytest` **214 항목 전부 통과** |

---

## 1. 왜 이 에이전트인가

금융회사 지점과 소규모 가상자산사업자(VASP)의 준법 담당자는 **PC 앞에 없을 때** 판단을 요구받습니다.
"손님이 현금 900만 원씩 세 번 나눠 넣었는데 보고해야 하나요?"라는 질문은
지점 창구에서, 전화 통화 중에, 이동 중에 나옵니다. 지금은 이 질문이 **사람의 기억과 검색**에 맡겨져 있고,
틀리면 과태료·형사 리스크가 됩니다.

이 에이전트는 그 자리에서 다음을 합니다.

1. **듣고 되묻습니다** — 금액·횟수·형태·명의 중 빠진 것만 질문합니다(슬롯 필링).
2. **계산합니다** — 고액현금거래(CTR)·의심거래보고(STR)·고객확인(CDD/EDD)·가상자산·외국환·지급정지 규칙을 **결정론 코드**로 판정합니다.
3. **근거를 말합니다** — 판정마다 조문을 인용합니다(예: 「특정금융정보법 제4조의2」).
4. **모르면 모른다고 합니다** — 지식베이스에 없거나 유사도가 임계 미달이면 **기권**합니다. 조문을 지어내지 않습니다.
5. **개인정보를 가립니다** — 주민번호·계좌·카드·전화·이메일·이름·주소를 마스킹하고, 원문은 저장하지 않습니다.
6. **요약과 연결을 제공합니다** — DTMF 1번 요약, 2번 실무자 연결, 3번 종료.
7. **망설이면 멈춥니다(의도적 마찰)** — "그냥 진행해도 되나요?"처럼 발신자가 확신 없이 밀어붙이면
   거래를 그대로 처리하지 말라고 먼저 말하고, **AI는 근거만 정리한 뒤 최종 판단·고객 응대는 준법감시
   담당자에게 넘깁니다.** AI가 설득하는 것이 아니라 첫 번째 방어선에서 멈추는 역할이고, 사람이 마지막
   방어선입니다(카카오뱅크 AI-Safety 콜봇 사례: 도입 한 달 10만 건 예방 안내, 이체취소율 +54%).

### 통화 예시 (실제 렌더링 결과)

```
나      여보세요? 손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?

감독관   말씀하신 이천칠백만 원 규모의 현금 거래 3건은 고액현금거래 보고(CTR) 대상입니다.
        현금등 이천칠백만 원으로 1거래일 기준 천만원 이상입니다.
        근거는 특정금융정보법 제4조의2, 금융회사등의 고액 현금거래 보고 조항입니다.
        거래일부터 30일 이내에 CTR로 보고하세요.
        이어서 보고 회피 목적의 분할 의심입니다. 금액을 나눠 보고 기준을 피하려는 정황이 있으면
        분할 사실 자체를 보고해야 합니다. 근거는 특정금융정보법 제4조의2 …
        그 밖에 고객확인(CDD) 이행 확인도 함께 확인하세요.
        수취인이나 자금 출처에서 더 걸리는 부분이 있으면 말씀해 주세요.
        요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번입니다.
        (이 마무리 두 문장은 턴마다 표현이 조금씩 달라집니다 — 같은 대사가 반복되면 사람이 아니라 기계로 들리기 때문입니다.)

나      잠깐만요, 의심거래보고는 금액 기준이 있나요?

감독관   기준부터 정리해 드리겠습니다. 고액현금거래보고는 현금등 천만 원 이상을 같은 고객,
        1거래일 기준으로 주고받으면 대상이고, 거래일부터 30일 이내에 보고합니다. …
        말씀하신 거래 금액은 이천칠백만 원 3건으로 그대로 두었습니다.
        기준 금액은 거래 금액에 더하지 않습니다.
```

전체 대본은 `python3 scripts/demo_call.py` 로 그대로 재생됩니다(네트워크·API 키 불필요).

---

## 2. 빠르게 실행

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# 브라우저에서 http://localhost:8000/simulator  → 전화번호 없이 대화
pytest -q                                        # 90 passed
```

- `/simulator` — 마이크(Chrome/Edge) 또는 텍스트로 대화. 오른쪽 패널에 판정·조문·마스킹 카운터가 실시간으로 뜹니다.
- `/twiml` — Twilio가 받는 TwiML(실제 통화 연결점)
- `/health`, `/stats` — 상태와 **개인정보 없는** 집계(마스킹 건수, 첫 토큰 지연 p50/p95)
- `POST /api/call` — 심사자용 아웃바운드 트리거(비밀번호 보호)

### 실제 전화를 붙이려면 (약 10분)

1. Twilio 계정 준비 — **체험 계정은 ConversationRelay를 쓸 수 없습니다.** 대회 등록자는 **$25 프로모션 코드**를 요청할 수 있습니다(공식 규칙 「Twilio Promo Codes」).
2. 공개 HTTPS 주소 확보 — 로컬이면 `ngrok http 8000` 또는 Render/Fly 배포.
3. 환경변수 설정(아래 표) — 특히 `PUBLIC_BASE_URL`(wss 주소의 기준), `TWILIO_AUTH_TOKEN`.
4. Twilio 콘솔에서 번호 구매 → **Voice "A call comes in" = Webhook, `https://<host>/twiml`, HTTP POST**.
5. 번호로 전화를 걸면 ConversationRelay가 `wss://<host>/ws`로 붙습니다.

| 환경변수 | 필수 | 설명 |
|---|---|---|
| `PUBLIC_BASE_URL` | 예 | `https://voice.example.com` — `/twiml`이 `wss://…/ws`를 만들 때 사용 |
| `TWILIO_AUTH_TOKEN` | 실서비스 예 | X-Twilio-Signature 검증, 아웃바운드 호출 |
| `TWILIO_ACCOUNT_SID` / `TWILIO_FROM_NUMBER` | 아웃바운드 | `/api/call` 트리거용 |
| `REQUIRE_SIGNATURE` | 아니오 | `true`면 서명 없는 요청·핸드셰이크 거부 |
| `TRIGGER_PASSWORD` | 아니오 | 설정 시 `/api/call` 활성화 |
| `ENABLE_TEST_RECORDING` | 아니오 | **테스트 통화 1건용 임시 스위치** — `true`면 `/twiml`이 `<Connect>` 앞에 `<Start><Recording channels="dual">`를 넣어 통화를 Twilio에 녹음하고(인사말·개인정보 답변이 녹음 사실을 알림), 상태 콜백은 `/recording-status`로 받습니다. 기본 `false` |
| `TTS_VOICE` | 아니오 | 기본 `ko-KR-Wavenet-A` (Twilio 지원 보이스로 교체) |
| `RETRIEVE_THRESHOLD` | 아니오 | 기권 임계(기본 12.0) |
| `LLM_ENABLED` / `LLM_PROVIDER` / `LLM_MODEL` | 아니오 | 켜면 표현만 다듬음(기본 꺼짐) |

전체 목록은 `.env.example`.

---

## 3. 설계 원칙 — "계산은 코드, 말은 모델"

| 층 | 하는 일 | 왜 |
|---|---|---|
| `rules.py` | 금액·횟수·채널·명의를 뽑아 CTR/STR/CDD/EDD/가상자산/외환/지급정지 판정 | 규제 판단은 **재현 가능**해야 한다. 같은 입력은 같은 출력이어야 하고, 심사·감사에서 "왜 이 판정인가"를 코드로 보여줄 수 있어야 한다 |
| `retrieval.py` | 한글 n-gram BM25 + 도메인 동의어 + 조문 인용 부스트 | 형태소 분석기 없이도 "쪼개기"→분할·제4조의2 처럼 **말로 하는 표현**을 조문으로 잇는다 |
| `privacy.py` | 발화·응답 양방향 마스킹, 누출 차단 카운터 | 개인정보가 규칙 엔진·모델·로그에 닿지 않게 한다 |
| `agent.py` | 의도·슬롯·문장 렌더링(한/영) | 전화에서 이해되는 **짧은 문장**과 되묻기 |
| `llm.py` (선택) | 사실 문장을 말투만 다듬음 | 모델이 조문을 새로 만들면 **폐기**하고 템플릿으로 되돌린다 |
| `session.py` | 토큰 스트리밍·끼어들기·침묵·재연결·DTMF | "기술 데모"가 아니라 **전화 품질** |
| `speech.py` | 금액 한글 수사 · 세로 발화(쉼) · 끝맺음 | 한 줄로 흘리지 않고 어절마다 눌러 읽기 |

이 분리가 이 프로젝트의 핵심 주장입니다.
LLM에게 "STR 요건 알려줘"라고 묻는 순간 환각 위험이 생기지만,
금액 비교·기한 계산·조문 선택을 코드가 끝내고 모델이 문장만 다듬으면 **환각이 들어갈 자리가 없습니다.**

---

## 4. 근거의 범위 (정직하게)

- 인용하는 조문은 `data/kofiu_legal_db.json`의 **7개 법령 45개 조문**뿐입니다:
  특정금융정보법(13) · 테러자금금지법(5) · 범죄수익은닉규제법(3) · 가상자산이용자보호법(7) ·
  통신사기피해환급법(7) · 전자금융거래법(4) · 외국환거래법(6).
- 조문 원문은 국가법령정보센터 공개 원문을 옮긴 것이고, 시행령 위임 금액(예: CTR 1천만원)은 **현행 값**으로 명시했습니다.
- 범위 밖 질문("오늘 점심 뭐 먹지?")은 **기권**합니다. 테스트로 고정했습니다.
- 안내는 **1차 판단 보조**이며 법적 판단이 아닙니다. 최종 판단은 기관 준법감시 절차의 몫입니다.

---

## 5. 개인정보

- 발화는 엔진에 들어가기 전에 마스킹됩니다(주민번호·계좌·카드·전화·이메일·이름·주소).
- 에이전트가 말하는 문장도 **출력 직전에 다시 검사**합니다(누출 차단).
- 원문은 디스크에 쓰지 않고, 통화가 끝나면 메모리 상태를 버립니다(재연결 유예 20초만 유지).
- `/stats`는 개인정보 없는 집계만 노출합니다. 자세한 내용은 `SECURITY_PRIVACY.md`.

---

## 6. 저장소 구성

```
app/
  main.py          FastAPI: /twiml · /ws · /simulator · /api/call · /health · /stats
  protocol.py      ConversationRelay 메시지 검증·생성 (inbound/outbound)
  session.py       통화 세션: 토큰 스트리밍·interrupt·silence·reconnect·DTMF
  agent.py         의도·슬롯·판정 문장(한/영)·기권
  rules.py         금액 파서(한국어 수사) + 결정론 규칙
  retrieval.py     BM25 + 동의어 + 조문 부스트
  privacy.py       마스킹·누출 가드·집계
  speech.py        음성 출력용 금액 표기 (2,700만 원 → 이천칠백만 원)
  twiml.py         TwiML 생성(XML 이스케이프)
  signature.py     X-Twilio-Signature 검증
  outbound.py      아웃바운드 발신(심사자 트리거)
  static/          index.html · simulator.html
data/kofiu_legal_db.json
tests/             229 항목
scripts/           demo_call.py · screenshot_simulator.py · make_architecture.py
docs/              architecture.png · simulator.png
```

## 7. 문서

- `ARCHITECTURE.md` — 요청 흐름, 프로토콜, 상태 기계, 지연 설계
- `SUBMISSION.md` — Devpost 제출 문안(영문/국문), 요건 체크리스트
- `DEMO_SCRIPT.md` — 3분 데모 영상 대본(국문/영문), 촬영 순서
- `SECURITY_PRIVACY.md` — 개인정보 흐름과 보장 범위
- `VERTICAL_SPEECH.md` — 세로 발화: 문장 생성·템플릿·발화 직전 세 겹의 호흡 규칙과 검증 범위
- `DEPLOY.md` — 배포·Twilio 콘솔 설정·비용
- `NOTICE` — 법령 데이터 출처

## 8. 라이선스

MIT (`LICENSE`). 법령 데이터는 국가법령정보센터 공개 자료를 인용했고 출처를 `NOTICE`에 적었습니다.
