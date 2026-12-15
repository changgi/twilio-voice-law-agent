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
