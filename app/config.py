"""Runtime settings.

Every value can be set through the environment (see ``.env.example``).  The
defaults are chosen so that ``uvicorn app.main:app`` runs with **no credentials
at all**: the deterministic rule engine and the article database answer the
caller, and nothing is sent to a third-party model.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

# Hosting platforms that mount secrets as files instead of environment
# variables (Render "Secret Files" does both: /etc/secrets/<name> and a copy
# at the app root) are read from here when the environment variable is empty.
SECRETS_DIR = Path(os.getenv("SECRETS_DIR", "/etc/secrets"))


def _env_or_file(name: str) -> str:
    """Environment variable first, then a mounted secret file."""
    value = os.getenv(name, "").strip()
    if value:
        return value
    for candidate in (SECRETS_DIR / name, SECRETS_DIR / name.lower(), ROOT / name.lower()):
        try:
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except OSError:
            continue
    return ""


@dataclass(frozen=True)
class Settings:
    # --- Twilio -------------------------------------------------------
    # Auth token is used for X-Twilio-Signature validation and for the
    # outbound-call trigger.  Empty = validation off (local demo only).
    twilio_auth_token: str = ""
    twilio_account_sid: str = ""
    twilio_from_number: str = ""
    require_signature: bool = False

    # Public HTTPS origin of this service, e.g. https://voice-aml.onrender.com
    public_base_url: str = "http://localhost:8000"

    # --- Voice session ------------------------------------------------
    language: str = "ko-KR"
    tts_provider: str = "Google"
    voice: str = "ko-KR-Wavenet-A"
    transcription_provider: str = "Deepgram"
    speech_model: str = "nova-3-general"
    speech_timeout_ms: int = 900
    welcome_greeting: str = (
        "안녕하세요, 통화 감독관입니다. "
        "의심스러운 거래나 보고 의무에 대해 말씀해 주시면, 근거 조문과 함께 바로 안내해 드립니다."
    )
    silence_timeout_s: float = 8.0
    max_turns: int = 40

    # --- Vertical speech ("세로 발화") -------------------------------
    # Speak in short vertical units instead of one horizontal ribbon: a pause
    # after every clause, one frame per sentence.  ``vertical_speech=False``
    # turns the extra pause off without touching any wording.
    vertical_speech: bool = True
    vertical_breath_ms: int = 240
    # --- Ending the call ---------------------------------------------
    # ConversationRelay plays the tokens asynchronously, so an `end` frame sent
    # as soon as the last token goes out cuts the last words of the answer (the
    # third live call lost the end of its closing line that way).  Before
    # ending, wait out the audio already queued: a pad plus the speaking time of
    # the turn (Korean TTS reads roughly six syllables a second).
    playout_tail: bool = True
    playout_pad_s: float = 1.0
    playout_sec_per_char: float = 0.16

    # --- Reasoning ----------------------------------------------------
    retrieve_threshold: float = 12.0
    llm_enabled: bool = False
    llm_provider: str = "anthropic"  # anthropic | openai | gemini
    llm_model: str = "claude-sonnet-4-5"
    llm_timeout_s: float = 6.0

    # --- Privacy ------------------------------------------------------
    # The caller's speech is masked before it reaches the rule engine or any
    # model.  Raw transcripts are never written to disk and are dropped when
    # the call ends.
    audit_log_path: str = ""  # empty = aggregate counters only, no file

    # --- Temporary call recording (test/demo package only) -------------
    # Off by default, and deliberately not part of the product's data path:
    # when on, /twiml asks Twilio to record the line itself (dual channel)
    # before ConversationRelay takes over, the greeting says so, and the
    # privacy answer says so too.  Turn it off (and redeploy) after the test
    # call so that the service keeps the "nothing stored" behaviour.
    test_recording_enabled: bool = False
    recording_notice: str = "이 통화는 테스트를 위해 녹음됩니다. "
    recording_status_path: str = "/recording-status"

    # --- Access -------------------------------------------------------
    trigger_password: str = ""  # empty = outbound trigger disabled


@dataclass(frozen=True)
class AgentProfile:
    """What the agent says about itself."""

    name: str = "통화 감독관"
    english_name: str = "Voice AML Desk"
    agency_label: str = "금융회사 준법감시 현장 지원"
    knowledge_label: str = "7개 법령 45개 조문 (특정금융정보법·테러자금금지법·범죄수익은닉규제법·가상자산이용자보호법·통신사기피해환급법·전자금융거래법·외국환거래법)"
    disclaimer: str = (
        "제 안내는 1차 판단 보조이고 법적 판단이 아닙니다. "
        "최종 보고 여부는 기관의 준법감시 절차로 결정해 주세요."
    )
    extras: dict = field(default_factory=dict)


def load_settings() -> Settings:
    return Settings(
        twilio_auth_token=_env_or_file("TWILIO_AUTH_TOKEN"),
        twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", ""),
        twilio_from_number=os.getenv("TWILIO_FROM_NUMBER", ""),
        require_signature=_flag("REQUIRE_SIGNATURE", False),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        language=os.getenv("VOICE_LANGUAGE", "ko-KR"),
        tts_provider=os.getenv("TTS_PROVIDER", "Google"),
        voice=os.getenv("TTS_VOICE", "ko-KR-Wavenet-A"),
        transcription_provider=os.getenv("TRANSCRIPTION_PROVIDER", "Deepgram"),
        speech_model=os.getenv("SPEECH_MODEL", "nova-3-general"),
        speech_timeout_ms=_int("SPEECH_TIMEOUT_MS", 900),
        welcome_greeting=os.getenv(
            "WELCOME_GREETING",
            "안녕하세요, 통화 감독관입니다. "
            "의심스러운 거래나 보고 의무에 대해 말씀해 주시면, 근거 조문과 함께 바로 안내해 드립니다.",
        ),
        silence_timeout_s=_float("SILENCE_TIMEOUT_S", 8.0),
        max_turns=_int("MAX_TURNS", 40),
        vertical_speech=_flag("VERTICAL_SPEECH", True),
        vertical_breath_ms=_int("VERTICAL_BREATH_MS", 240),
        playout_tail=_flag("PLAYOUT_TAIL", True),
        playout_pad_s=_float("PLAYOUT_PAD_S", 1.0),
        playout_sec_per_char=_float("PLAYOUT_SEC_PER_CHAR", 0.16),
        retrieve_threshold=_float("RETRIEVE_THRESHOLD", 12.0),
        llm_enabled=_flag("LLM_ENABLED", False),
        llm_provider=os.getenv("LLM_PROVIDER", "anthropic"),
        llm_model=os.getenv("LLM_MODEL", "claude-sonnet-4-5"),
        llm_timeout_s=_float("LLM_TIMEOUT_S", 6.0),
        audit_log_path=os.getenv("AUDIT_LOG_PATH", ""),
        trigger_password=os.getenv("TRIGGER_PASSWORD", ""),
        test_recording_enabled=_flag("ENABLE_TEST_RECORDING", False),
        recording_notice=os.getenv("TEST_RECORDING_NOTICE", "이 통화는 테스트를 위해 녹음됩니다. "),
        recording_status_path=os.getenv("RECORDING_STATUS_PATH", "/recording-status"),
    )


settings = load_settings()
profile = AgentProfile()
