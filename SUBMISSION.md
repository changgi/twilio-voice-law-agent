# Devpost submission — copy/paste fields

**Hackathon:** Twilio Voice AI Hackathon (`twilio.devpost.com`)
**Track:** Track 1 — The Voice AI Agent
**Project name:** 통화 감독관 (Voice AML Desk)
**Tagline:** A 90-second phone call that turns a suspicious-transaction story into a grounded STR/CTR first pass — with exact article citations, instant PII masking, and zero raw data retention.
**Repo:** https://github.com/changgi/twilio-voice-law-agent <!-- public + LICENSE must be visible in the About section before submitting -->
**Video:** (3분 이내 · YouTube 공개) — 대본 `DEMO_SCRIPT.md`
**Phone number / trigger:** (Twilio 번호 또는 `POST /api/call` + 비밀번호)
**Built with:** twilio, conversationrelay, websockets, python, fastapi, uvicorn, bm25, httpx, docker
**Gallery:** `docs/simulator.png`, `docs/architecture.png`

---

## English description (paste into Devpost "About the project")

### Inspiration

In Korea, an anti-money-laundering decision is often made away from a desk. A branch
officer with a customer at the window, or the compliance lead of a small virtual-asset
business, has to answer one question on the spot: *does this transaction have to be
reported, and under which article?* The answer decides a 30-day filing deadline, a
fine, sometimes a criminal exposure. Today that answer lives in a person's memory and
a PDF.

We built a phone line for that question. Dial it, describe the transaction in plain
Korean, and 90 seconds later you have a first-pass judgment, the exact article, and a
summary you can attach to the case file — without saying a single account number out
loud that gets stored anywhere.

### What it does

**통화 감독관 (Voice AML Desk)** is a real-time voice agent that picks up the phone and
runs an AML/CFT first-pass review:

1. **Listens and asks only what is missing.** Amount, number of transactions, channel
   (cash / transfer / foreign remittance / virtual asset), account age, third-party
   involvement. It parses Korean money the way people say it — "구백만 원씩 세 번" becomes
   3 × KRW 9,000,000 = KRW 27,000,000.
2. **Decides with code, not with a model.** CTR (cash ≥ KRW 10M per business day, 30-day
   filing), structuring (splitting to avoid reporting is itself reportable), STR (no
   amount threshold, "reasonable ground"), CDD/EDD, virtual-asset surveillance, foreign
   exchange reporting, telecom-fraud payment suspension. Each verdict carries the article
   it comes from.
3. **Cites the article and reads it back.** "근거는 특정금융정보법 제4조의2입니다" — and if you ask
   "which article?", it quotes the statute text it actually holds.
4. **Abstains instead of inventing.** The knowledge base is 7 statutes / 45 articles from
   the National Law Information Center. Anything outside it — or below the retrieval
   threshold — gets "that is not in the statutes I hold", never a plausible-sounding lie.
5. **Masks personal data before anything else sees it.** RRN, account, card, phone,
   email, name and address are masked in memory on arrival; only the masked sentence
   reaches the rule engine. A second guard checks everything the agent is about to say.
6. **Stops instead of persuading — intentional friction.** When the caller is unsure and
   about to push the transaction through ("can I just proceed?"), the agent says plainly
   not to move the money yet, holds the case, and hands the final judgement and the
   customer conversation to the compliance officer. The AI is the first line (stop); the
   human is the last (persuade). This follows the KakaoBank AI-Safety call-bot result in
   Korea (about 100,000 preventive notices in the first month, payment-cancellation rate
   up 54%).
7. **Hands over gracefully.** DTMF 1 replays a structured summary, 2 transfers to a human
   (`end` with `handoffData`), 3 ends the call. Silence is handled with the agent's own
   timer, because ConversationRelay sends no prompt when nobody speaks.

It answers English calls too, switching TTS/STT mid-session, with short English glosses of
the same articles — so a judge who calls and says "what is the CTR deadline?" gets an
answer instead of a wall of Korean.

### How we built it

* **Twilio ConversationRelay** does the hard part: STT, TTS, turn-taking and barge-in.
  Our TwiML turns on `interruptible="any"`, `dtmfDetection`, `applicationReconnect` and
  Korean speech hints for the domain vocabulary (의심거래보고, 고액현금거래, 대포통장…).
* **A WebSocket server in Python/FastAPI** (`/ws`) implements the ConversationRelay
  message contract exactly — and validates every outbound frame against Twilio's rules
  before sending it, so an invalid field (error 64107) cannot slip in.
* **Streaming tokens, not one blob.** The reply is chunked and sent token by token with
  `last:false … last:true`; `/stats` measures first-token latency (p50/p95).
* **Session state machine** for the things callers notice: interrupt cancels the
  in-flight stream, a silence timer asks "계속 계시나요?", and a reconnect (same `callSid`)
  resumes the facts the caller already gave instead of starting over.
* **Retrieval by BM25 over Korean character n-grams** with domain synonym expansion
  ("쪼개기" → 분할·제4조의2, "대포통장" → 접근매체·전자금융거래법). No morphological analyser, no
  vector database, no network call — it answers in about a millisecond.
* **Optional LLM layer that may only rephrase.** If enabled, the model receives the
  decided facts, the draft sentence and the allowed citations. Output with a citation
  outside that set is discarded and the template is spoken. The demo runs with the LLM
  off entirely, which is why it is fast, cheap and reproducible.

### Challenges

* **Voice UX vs. regulatory density.** A statute sentence is 60 words; a phone answer has
  to be two. We rewrote every rule as "verdict → basis → action" and capped speech
  segments, keeping the article number as the anchor.
* **Interruptions and silence.** Getting barge-in to feel natural meant cancelling the
  token stream between sends (not after the sentence) and never re-sending a cancelled
  tail.
* **Korean number parsing.** "1억2천만원", "구백만 원씩 세 번", "2,700만 원" all have to land on
  the same integer, and "900" in "900만원" must not be mistaken for an account number by
  the masking pass.
* **Making disclosure safe.** We had to separate "what the rule engine knows" from "what
  the model may say", then prove it with tests (`test_llm.py` rejects invented citations).

### Accomplishments

* 266 automated tests: protocol validation, TwiML escaping, signature check, PII masking
  matrix, amount parsing, every rule, off-topic abstention, LLM streaming guard (an invented
  citation or number is rejected), deterministic fallback on provider failure, follow-up
  context answers, English/US comparison, and end-to-end conversations over a real
  WebSocket (including reconnect and handoff).
* A browser simulator (`/simulator`) that runs the same brain, so the demo and the
  judges' review do not depend on a phone number being free at that moment.
* Zero-retention by construction: `/stats` exposes `raw_chars_stored: 0` and a count of
  masked items by kind — the only artefacts of a call.

### What we learned

Grounding is not a prompt, it is an architecture. Once the arithmetic, the threshold and
the article selection are code, the model becomes a voice coach instead of a source of
truth — and a phone agent becomes something a compliance officer could actually be
allowed to use.

### What's next

* Branch/language-specific playbooks (the rules already carry an institution profile hook).
* A spoken STR draft at the end of the call, emailed to the compliance mailbox.
* More statutes (자본시장법, 보험업법) and a diff view when 시행령 amounts change.

## Hybrid upgrade (2026-12-18) — Devpost About 에 추가한 절

> ## Hybrid upgrade (Dec 18): code decides, the LLM streams the wording
>
> The first version kept the model off during the demo. The Twilio criteria also ask how
> well an AI model is integrated into the voice conversation — so the line now runs as a
> hybrid: the deterministic engine still decides every amount, deadline and article, and a
> live LLM streams the spoken wording of that decided draft, sentence by sentence.
>
> - **Grounded by construction.** The model receives only the decided facts, the draft
>   and the allowed citations. Every streamed sentence is checked before it reaches the
>   TTS: an article outside the allowed set, or a number that is not in the draft, is
>   never spoken and the stream stops. If no valid sentence arrives, the deterministic
>   template is spoken instead. The provider is bounded by a 6-second timeout.
> - **Real streaming, measured.** The first validated sentence goes to ConversationRelay
>   as soon as its full stop arrives, while the rest is still generating. `/stats` and the
>   desk show `first_token_ms` (first spoken token) and `llm_first_token_ms` (provider
>   time-to-first-token).
> - **Follow-ups keep the context.** "그럼 보고는 언제까지 해야 하나요?" ("So when do I have
>   to report?") used to fall below the retrieval threshold and answer "that isn't in the
>   statutes I hold." Questions about the case on the table — deadline, where to file,
>   how, the penalty — are now answered from the case state (CTR: 30 days from the
>   transaction date, Article 4-2; STR: without delay, Article 4; filing goes to KoFIU;
>   Article 17 penalties), with the LLM phrasing that answer.
> - **English judges hear the comparison directly.** An English caller switches TTS/STT
>   mid-call and the verdict is given beside the U.S. thresholds a FinCEN-literate
>   reviewer already knows: CTR vs the FinCEN CTR at $10,000 in cash (Korea: KRW 10
>   million, about $7,000), STR vs SAR (no minimum amount, reasonable ground), CDD/EDD
>   vs KYC and enhanced due diligence. "What is a CTR?" or "tell me about SAR" gets a
>   plain glossary answer, and Korean returns the line to Korean automatically.
> - **The live judgement desk (`/desk`)** now shows the masking before/after as a safe
>   pattern only (`***-***-****** → [계좌번호]`), each verdict with its article title,
>   basis and action, the hybrid/rule mode, and `first_token_ms`. The simulator's side
>   panel shows the same.
>
> The suite is now 266 automated tests plus 14 simulator client scenarios (up from 214).
> The new tests pin the stream guard (an invented article or number is rejected), the
> deterministic fallback when the provider fails, the language switch in both
> directions, the follow-up answers, and the desk's safe mask patterns.

---

## 국문 요약 (포트폴리오·SNS용)

> **통화 감독관(Voice AML Desk)** — 의심 거래를 전화 한 통으로 1차 판단하는 음성 AI.
> Twilio ConversationRelay가 음성을 맡고, 우리 코드가 판단을 맡습니다. 금액·횟수·형태를
> 되물어 채운 뒤 고액현금거래(CTR)·의심거래보고(STR)·고객확인(CDD/EDD) 해당 여부를 결정론
> 규칙으로 계산하고, 근거 조문(특정금융정보법 제4조의2 등)을 그대로 인용합니다. 지식베이스에
> 없는 질문은 지어내지 않고 기권하며, 통화 중 나온 계좌·주민번호·전화번호는 즉시 마스킹되고
> 원문은 저장되지 않습니다. 266개 자동 테스트·브라우저 시뮬레이터·실시간 판정 데스크 포함.

---

## Submission requirements checklist (공식 요건 대비)

| 요건 | 상태 | 근거 |
|---|---|---|
| ConversationRelay로 동작하는 음성 에이전트 | 구현 완료 · 실통화 미검증 | `app/twiml.py`, `app/main.py:/ws`, 프로토콜 E2E 테스트 2건 |
| 텍스트 설명 (무엇·누구·Twilio 사용) | 완료 | 이 문서 상단 영문 설명 |
| 공개 코드 저장소 + 라이선스 상단 노출 | **대기** | 저장소 생성·푸시 완료(비공개). 제출 시 **Public 전환 + MIT 라이선스 노출** 필요 |
| 3분 이내 데모 영상(YouTube 공개) | **대기** | 대본 완료(`DEMO_SCRIPT.md`). 실통화 녹화는 Twilio 번호 필요 |
| 전화번호 또는 아웃바운드 트리거 + 자격증명 | **대기** | `POST /api/call` 구현·테스트 완료. 번호 구매·배포는 창기님 계정 필요 |
| (선택) 아키텍처 문서 | 완료 | `ARCHITECTURE.md`, `docs/architecture.png` |
| 신규/기존 프로젝트 규정 | 해당 | 규칙 엔진·법령 DB는 기존 자산(`kofiu-harness`)을 재사용하되, **음성 계층·마스킹·검색·프로토콜·세션·테스트 전체를 2026-12-16에 새로 작성**했음(대회 기간 2026-12-01 이후). 제출 문안에 이 사실을 명시할 것 |

## 제출 전 남은 창기님 작업 (3단계)

1. Twilio 계정: 대회 등록자 프로모션 코드($25) 요청 → 번호 구매 → Voice webhook을 `https://<host>/twiml`로.
2. 배포: Render/Fly/Railway 중 하나에 이 저장소 연결(`DEPLOY.md`), `PUBLIC_BASE_URL` 설정.
3. 녹화: `DEMO_SCRIPT.md` 대로 3분 영상 → YouTube 공개 → Devpost에 링크·번호 기입 → 제출.

---

## Devpost 드래프트 상태 (2026-12-16 00:55 KST 기준)

- 드래프트 URL: https://devpost.com/submit-to/31893-twilio-voice-ai-hackathon/manage/submissions/1350914-voice-aml-desk
- 표시 상태: **Draft · 2/5 steps done** (마감까지 41일)
- 저장 완료된 항목
  - Project overview: 이름 `통화 감독관 (Voice AML Desk)`, 엘리베이터 피치
  - Project details: `## About the project` 전문(영문, 6,240자), Built with `twilio`
  - Additional info: Country of Residence `Korea Republic of`, Track **1**, New/Existing `Existed & Updated` + 사유, Submitter Type `Individual`, 기술 요건 설명(ConversationRelay 사용 방식), 스킬 `Significantly`, Twilio 재직 `No`
- **비어 있는 필수 항목** (외부 준비가 끝나야 채울 수 있음)
  1. Public code repository URL — 저장소가 아직 비공개
  2. Working demo / test build URL — 배포 주소 없음
  3. Phone number 또는 hosted trigger(+자격증명) — Twilio 번호 없음
  4. 동의 체크박스 2개(성년·참가 가능 지역) — **창기님 본인의 확인 서명 성격이라 대신 체크하지 않았습니다**
  5. 데모 영상 URL(YouTube) — 녹화 전
  6. Terms & Official Rules 동의 체크 + `Submit project` — 제출은 창기님 몫
- 썸네일/갤러리 이미지: `docs/simulator.png`, `docs/architecture.png` (업로드 대기)
- Built with 태그는 현재 `twilio` 1개. 권장 추가: `conversationrelay`, `python`, `fastapi`, `websockets`, `bm25`
