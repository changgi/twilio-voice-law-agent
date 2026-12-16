import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# A public HTTPS origin is required for the TwiML to carry a wss:// URL.
os.environ.setdefault("PUBLIC_BASE_URL", "https://voice.example.com")
os.environ.setdefault("LLM_ENABLED", "false")
os.environ.setdefault("REQUIRE_SIGNATURE", "false")
# Before ending a call the service waits out the audio it has queued (see
# PLAYOUT_TAIL).  The tests skip the wall-clock wait and exercise the guard
# directly with tiny settings.
os.environ.setdefault("PLAYOUT_TAIL", "false")
