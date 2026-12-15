"""Network read-only status checks. No inference, no POST, never print credentials."""
import os
import sys
from pathlib import Path
import urllib.request

if __name__ == "__main__" and not __package__:
    # Script mode only: importers (tests) must not get the checkout root
    # prepended to sys.path (Amazon Q review on #118, applied in #128).
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

from config import local_url
from healthcheck import NoRedirect

SERVICES = (
    ("LiteLLM", "LITELLM_BASE_URL", "http://127.0.0.1:8000/v1"),
    ("STT", "STT_BASE_URL", "http://127.0.0.1:18083/v1"),
    ("audio.cpp ASR", "ASR_HUB_BASE_URL", "http://127.0.0.1:18080/v1"),
    ("audio.cpp TTS", "TTS_HUB_BASE_URL", "http://127.0.0.1:18081/v1"),
)


def main() -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    failed = False
    for label, key, default in SERVICES:
        try:
            root = local_url(os.getenv(key, default), key).removesuffix("/v1")
            whisper = key == "STT_BASE_URL" and os.getenv("STT_MODEL", "nemotron-asr").strip() == "whisper-1"
            url = root + ("/health" if whisper else "/v1/models")
            with opener.open(url, timeout=3) as response:
                print(f"{label}: HTTP {response.status}")
                failed |= response.status != 200
        except (OSError, ValueError) as exc:
            print(f"{label}: UNAVAILABLE ({type(exc).__name__})")
            failed = True
    return int(failed)


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print(__doc__.strip())
        print(
            "\nUsage: python tools/doctor.py [--help]\n\n"
            "Probes LiteLLM, STT, auxiliary ASR, and TTS metadata endpoints with\n"
            "credential-free GETs (see SERVICES; endpoints come from LITELLM_BASE_URL,\n"
            "STT_BASE_URL/STT_MODEL, ASR_HUB_BASE_URL, TTS_HUB_BASE_URL in .env).\n"
            "Exits nonzero if any probe is unavailable or non-200."
        )
        raise SystemExit(0)
    # Checkout-root .env explicitly (tools/ has none): deterministic under
    # coverage and foreign cwds, unlike stack-walking dotenv discovery.
    _here = Path(__file__).resolve().parent
    _env = _here / ".env"
    if not _env.exists() and _here.name == "tools":
        _env = _here.parent / ".env"
    load_dotenv(_env, override=False)
    raise SystemExit(main())
