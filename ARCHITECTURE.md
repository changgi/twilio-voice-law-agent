# Architecture

![architecture](docs/architecture.png)

## 1. Request flow

### Inbound call

1. Caller dials the Twilio number. Twilio fetches `POST https://<host>/twiml`.
2. `app/twiml.py` returns:

```xml
<Response><Connect><ConversationRelay
  url="wss://<host>/ws" language="ko-KR" ttsProvider="Google" voice="ko-KR-Wavenet-A"
  transcriptionProvider="Deepgram" speechModel="nova-3-general"
  speechTimeout="900" interruptible="any" dtmfDetection="true"
  applicationReconnect="true" hints="의심거래보고,고액현금거래,...">
  <Parameter name="tenant" value="bank-a"/>
</ConversationRelay></Connect></Response>
```

3. Twilio opens `wss://<host>/ws` and sends `setup` (call metadata + `customParameters`).
4. Twilio sends `prompt` when the caller finishes a turn:

```json
{"type":"prompt","voicePrompt":"현금 구백만원씩 세 번 넣었어요","last":true,"lang":"ko-KR"}
```

5. `privacy.mask()` strips personal data → `agent.respond()` decides the reply →
   `session._stream()` sends `text` tokens (`last:false` … `last:true`).
6. On a barge-in, Twilio sends `interrupt`; `session` cancels the in-flight token
   stream immediately so the caller is never talked over.
7. `end` (with `handoffData`) returns control to Twilio for the human handoff.

### Outbound (judge trigger)

`POST /api/call {"to":"+82…"}` → `outbound.place_outbound_call()` → Twilio REST
`Calls.json` with `Url=https://<host>/twiml`, so the same conversation starts on
the judge's phone. Password-protected (`X-Trigger-Password`).

### Browser simulator

`/simulator/ws` reuses the same `CallSession`/`ComplianceAgent` with a tiny JSON
protocol (`user` / `token` / `turn` / `delivery` / `dtmf` / `end` / `language`).
It exists so the demo can be recorded and reviewed **without** a phone number,
and so the same code path can be exercised in CI.  The `turn` message carries
the verdicts, citations and hybrid mode; the `delivery` message that follows
the last token carries `first_token_ms`, `llm_first_token_ms`, `model_used` and
whether the deterministic fallback spoke.

## 2. Message protocol

`app/protocol.py` implements both directions of the Twilio contract.

| Direction | Types |
|---|---|
| from Twilio | `setup`, `prompt`, `dtmf`, `interrupt`, `info`, `error` |
| to Twilio | `text`, `play`, `sendDigits`, `language`, `config`, `hints`, `end` |

Every outbound message is validated against ConversationRelay's rules before it
is sent (unknown field → error 64107; bad `interruptible` → 64101; `handoffData`
must be a JSON string). That validation is unit-tested, so a future change
cannot silently start sending invalid frames.

## 3. Session state machine

```
            setup(callSid)                      prompt(last=true)
   ──────────────────────────►  LISTEN  ──────────────────────────►  THINK
         (resume if reconnect)     ▲                                   │
                                   │ silence timer fires               ▼
                                   └──────────────  SPEAK  ◄─── stream text tokens
                                                      │
                              interrupt ──────────────┘ (cancel stream, back to LISTEN)
                              dtmf 1/2/3        → summary / handoff / end
```

* **Silence** — ConversationRelay sends no `prompt` when nobody speaks, so the
  session runs its own timer (`SILENCE_TIMEOUT_S`, default 8s) and asks
  "계속 계시나요?" instead of leaving the caller in a void.
* **Reconnect** — `applicationReconnect="true"` makes Twilio replay buffered
  events into a fresh socket for the same `callSid`. `SessionStore` keeps the
  call state for a 20-second grace window (`schedule_drop`) so the facts the
  caller already gave survive the drop. Tested (`test_reconnect_resumes_the_case`).
* **Interrupt** — `_stop_speaking` event plus task cancellation; the pending
  tokens are never sent, so the agent stops mid-sentence like a person would.
* **DTMF** — 1 summary, 2 human handoff, 3 end, 0 repeat menu.

## 4. Where the latency budget goes

Audio path: Twilio STT → `prompt` → our reply → Twilio TTS.

* With the LLM layer off, the rule engine and BM25 index answer in **~1ms** on
  this machine (see `scripts/demo_call.py` output).
* Tokens are streamed as soon as they are computed; `/stats` reports
  `first_token_ms_p50/p95` measured inside the session.
* With `LLM_ENABLED=true` (hybrid), the model streams the rephrasing sentence by
  sentence (`llm.stream_polish`) and each validated sentence is sent to TTS as
  soon as its final punctuation arrives.  The first spoken frame therefore
  measures LLM time-to-first-token + one short sentence; the desk shows both
  `first_token_ms` (first token frame) and `llm_first_token_ms` (provider TTFT).
  The call is bounded by `LLM_TIMEOUT_S` (default 6s): a slow or failing provider
  falls back to the deterministic template, so a model can never silence the
  agent.

## 5. Judgment boundaries

* `rules.evaluate()` — deterministic, no model. Thresholds come from the statute
  text (`CTR_THRESHOLD = 10,000,000` with the delegation note).
* `retrieval.best(query, threshold)` — returns `None` below threshold; the agent
  then says it does not know. Off-topic questions are in the test suite.
* `llm.stream_polish()` — receives **facts + draft + allowed citations**, and
  yields the model's sentences one at a time.  Every sentence is checked before
  it is spoken: a citation outside the allowed set (Korean `제N조` or English
  `Article N`), a number that is not in the draft (`numeric_tokens`, Korean
  numeral amounts included), or an over-long sentence stops the stream and is
  never spoken.  If nothing was spoken yet the deterministic template takes over
  (`mode: rule`); the old `llm.polish()` whole-text path is kept for tests.
* Follow-ups (`agent._followup_answer`) — "when is it due?", "where do I report?",
  "what is the penalty?" are answered from the case state (`state.verdicts`):
  CTR 30 days · STR without delay · FIU filing · Article 17 penalties.  A
  question that names a new topic still goes to BM25 first.
* `privacy.PrivacyLedger` — counts masked items by kind, counts blocked outbound
  leaks, and asserts `raw_chars_stored == 0`.  The desk gets only the safe
  masking *shape* (`***-***-****** → [계좌번호]`), never the digits.

## 6. Data

`data/kofiu_legal_db.json` — 7 statutes, 45 articles, sourced from the National
Law Information Center (국가법령정보센터), with `quote: true/false` marking verbatim
vs. summarised text. The file is read-only at runtime; the index is built once
per process (`get_index()`).
