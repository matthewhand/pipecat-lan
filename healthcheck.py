"""Local dependency health probe for the single Pipecat service.

Checks the WebRTC runner plus the loopback STT and TTS metadata endpoints.
GET-only; no credentials, inference, LAN binding or provider calls.
"""
import os
import urllib.request

HOST = os.getenv("PIPECAT_HOST", "10.0.0.30")
PORT = os.getenv("PIPECAT_PORT", "8186")
URLS = (
    f"http://{HOST}:{PORT}/status",
    "http://127.0.0.1:18083/v1/models",
    "http://127.0.0.1:18081/v1/models",
)


def main() -> int:
    for url in URLS:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status != 200:
                    return 1
        except Exception:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
