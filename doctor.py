"""Network read-only status checks. No inference, no POST, never print credentials."""
import json
import os
import urllib.error
import urllib.request
from dotenv import load_dotenv
from config import local_url

load_dotenv(override=False)
SERVICES = (
    ("LiteLLM", "LITELLM_BASE_URL", "http://127.0.0.1:8000/v1", "/models"),
    ("Whisper", "STT_BASE_URL", "http://127.0.0.1:18083/v1", "/../health"),
    ("audio.cpp ASR", "ASR_HUB_BASE_URL", "http://127.0.0.1:18080/v1", "/models"),
    ("audio.cpp TTS", "TTS_HUB_BASE_URL", "http://127.0.0.1:18081/v1", "/models"),
)

def main():
    for label, key, default, path in SERVICES:
        url = local_url(os.getenv(key, default), key)
        if path == "/../health":
            url = url.removesuffix("/v1") + "/health"
        else:
            url += path
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="GET"),
                                        timeout=3) as resp:
                print(f"{label}: HTTP {resp.status}")
        except (OSError, urllib.error.HTTPError) as exc:
            print(f"{label}: UNAVAILABLE ({type(exc).__name__})")

if __name__ == "__main__":
    main()
