"""Network read-only status checks. No inference, no POST, never print credentials."""
import os
import urllib.request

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
    load_dotenv(override=False)
    raise SystemExit(main())
