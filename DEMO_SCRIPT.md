# 3분 데모 영상 대본 — 통화 감독관 (Voice AML Desk)

규칙: **첫 10~15초 안에 실제 통화가 돌아가는 장면**을 보여줍니다. 설정·로딩·빈 화면은 자릅니다.
심사위원은 3분을 넘겨 보지 않습니다. 아래 타임코드는 합계 **2분 40초**입니다.

촬영 전 준비 (10분)

1. `uvicorn app.main:app --port 8000` 실행(또는 배포 URL), `PUBLIC_BASE_URL` 설정.
2. Twilio 번호의 Voice webhook이 `https://<host>/twiml`인지 확인. 휴대폰을 스피커폰으로.
3. 화면: 왼쪽에 통화 로그(휴대폰 미러링 또는 Twilio Console → Calls → 실시간), 오른쪽에 `/simulator` 패널
   (판정·조문·마스킹 카운터가 보이게). 폰트는 크게, 알림은 끄고, 두 창만 띄웁니다.
4. 대사는 외우지 말고 **자연스럽게** 말합니다(아래는 말할 내용의 뼈대).

---

## 0:00–0:15  훅 — 이미 통화 중

**화면** 실제 다이얼 → 벨 → 상담원 인사가 들리는 순간부터 녹화 시작.

**나레이션(자막)**: "금융회사 준법 담당자가 창구에서 받는 질문입니다. 보고 대상일까요?"

**통화**
- 감독관: "안녕하세요, 통화 감독관입니다. 의심스러운 거래나 보고 의무에 대해 말씀해 주시면, 근거 조문과 함께 바로 안내해 드립니다."
- 나: "손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데, 보고해야 하나요?"

## 0:15–0:45  판단 + 근거 (핵심 장면)

- 감독관: "금액 2,700만 원, 3건, 현금, 분할 정황이라면 우선 두 가지가 걸립니다. 먼저 고액현금거래 보고 대상입니다. … 근거는 특정금융정보법 제4조의2입니다."
- 감독관: "거래일부터 30일 이내에 CTR로 보고하세요. 그다음, 보고 회피 목적 분할 의심 — 그 사실도 보고입니다."

**자막**: "판단은 코드 · 근거는 조문 · 같은 입력은 같은 출력"

## 0:45–1:05  끼어들기(barge-in)

상담원 말이 끝나기 전에 **일부러 끊고** 질문합니다.

- 나: "잠깐만요, 의심거래보고는 금액 기준이 있나요?"
- 감독관: (즉시 멈추고) "금액 기준은 없습니다. 합당한 근거가 있으면 지체 없이 보고합니다. 근거는 특정금융정보법 제4조입니다."

**자막**: "말 끊으면 바로 멈춥니다 — 실제 통화 품질"

## 1:05–1:30  개인정보 마스킹

- 나: "계좌번호가 110-123-456789이고 고객 연락처는 010-1234-5678인데, 이거 남나요?"
- 감독관: "계좌번호, 전화번호는 자동으로 가렸습니다. … 원문은 저장하지 않습니다."

**화면** `/simulator` 오른쪽 패널의 "마스킹 2건 (account, phone)", "원문 저장 0 bytes" 확대.

**자막**: "말하는 순간 가려지고, 원문은 0바이트"

## 1:30–1:50  범위 밖 질문 = 기권

- 나: "그리고 오늘 점심 뭐 먹을까요?"
- 감독관: "죄송합니다. 그 내용은 제가 가진 7개 법령 조문에서 확인되지 않습니다. 의심 거래 판단이나 보고 의무에 대해 말씀해 주시면 바로 도와드리겠습니다."

**자막**: "모르면 모른다고 — 조문을 지어내지 않습니다"

## 1:50–2:10  요약 · 실무자 연결 (DTMF)

- 나: (1번 누름) → 감독관: "지금까지 내용을 정리해 드립니다. … 금액 27,000,000원, 3건, 현금, 고액현금거래 보고 대상 …"
- 나: (2번 누름) → 감독관: "실무자 연결로 넘기겠습니다." → 통화 종료.

**자막**: "요약 1번 · 실무자 연결 2번 · 종료 3번"

## 2:10–2:40  구조와 마무리

**화면** `docs/architecture.png` (또는 README 상단) — 화살표를 따라가며 한 문장씩.

**나레이션(자막)**
- "Twilio ConversationRelay가 음성을 맡고, 우리 서버는 무엇을 말할지 결정합니다."
- "판정은 결정론 규칙, 근거는 7개 법령 45개 조문, 모델은 말투만 다듬습니다 — 인용이 틀리면 폐기합니다."
- "88개 테스트와 브라우저 시뮬레이터로 번호 없이도 검증됩니다."
- 마지막 화면: 저장소 URL + "1차 판단 보조, 법적 판단 아님".

---

## English voice-over (optional cut for international judges)

| Time | Line |
|---|---|
| 0:00 | "A branch officer has one question: does this have to be reported?" |
| 0:15 | "Cash, nine hundred thousand won, three times — CTR applies, Article 4-2, within 30 days. And the splitting itself is reportable." |
| 0:45 | "Cut in and it stops mid-sentence — real call quality, not a recording." |
| 1:05 | "Account and phone numbers are masked the moment they are spoken. Nothing raw is stored." |
| 1:30 | "Ask something outside the statutes and it abstains instead of inventing an article." |
| 1:50 | "Press one for a summary, two for a compliance officer." |
| 2:10 | "Twilio handles the voice; our code handles the judgment: deterministic rules, 45 grounded articles, and a model that may only rephrase." |

## 녹화 체크리스트

- [ ] 첫 15초 안에 실제 통화 소리
- [ ] 자막은 짧게, 한 줄 20자 이내
- [ ] 판정 장면에서 조문명이 화면에 보이게(확대)
- [ ] 마스킹 카운터 화면 확대
- [ ] 3분 초과 금지 (2:40 목표)
- [ ] 개인정보·실제 고객 정보가 화면에 노출되지 않게(테스트용 가상 데이터만)
