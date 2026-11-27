"""Vision support for raw-WS sessions: bounded JPEG store and `look` tool."""
from __future__ import annotations

import asyncio
import base64
import binascii
import time
from collections.abc import Awaitable, Callable
from typing import Any

from openai import AsyncOpenAI
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema

MAX_IMAGE_BYTES = 700 * 1024
DEFAULT_IMAGE_MAX_AGE_SECONDS = 30.0
DEFAULT_VISION_PROMPT = "Describe what you see concisely in 1 or 2 natural spoken sentences."

LOOK_SCHEMA = FunctionSchema(
    name="look",
    description="Look through the camera and describe what is currently visible.",
    properties={
        "question": {
            "type": "string",
            "description": "Optional specific question about what is in view.",
        }
    },
    required=[],
)


def parse_image_message(message: dict[str, Any]) -> bytes:
    """Validate and decode a client `image` JSON message into raw JPEG bytes."""
    mime = message.get("mime", "image/jpeg")
    if not isinstance(mime, str) or mime.lower() not in {"image/jpeg", "image/jpg"}:
        raise ValueError("mime must be image/jpeg")
    data = message.get("data")
    if not isinstance(data, str) or not data.strip():
        raise ValueError("data must be a nonempty base64 string")
    # Bound encoded length before decoding (~4/3 expansion).
    if len(data) > (MAX_IMAGE_BYTES * 4 // 3) + 16:
        raise ValueError(f"image exceeds {MAX_IMAGE_BYTES} byte limit")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("data is not valid base64") from exc
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"image exceeds {MAX_IMAGE_BYTES} byte limit")
    if len(raw) < 4 or not raw.startswith(b"\xff\xd8"):
        raise ValueError("image payload must be a JPEG")
    return raw


class ImageStore:
    """In-memory latest camera frame for a single WebSocket session."""

    def __init__(self):
        self._data: bytes | None = None
        self._updated_at: float = 0.0
        self._seq: int = 0
        self._event: asyncio.Event | None = None

    @property
    def seq(self) -> int:
        return self._seq

    def put(self, data: bytes) -> int:
        self._data = data
        self._updated_at = time.monotonic()
        self._seq += 1
        if self._event is not None:
            self._event.set()
        return self._seq

    def latest_bytes(self, *, max_age_seconds: float | None = DEFAULT_IMAGE_MAX_AGE_SECONDS) -> bytes | None:
        if self._data is None:
            return None
        if max_age_seconds is not None and (time.monotonic() - self._updated_at) > max_age_seconds:
            return None
        return self._data

    async def wait_for_new(self, after_seq: int, timeout: float = 2.0) -> bytes | None:
        if self._seq > after_seq and self._data is not None:
            return self._data
        event = asyncio.Event()
        self._event = event
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return self._data
        except TimeoutError:
            return None
        finally:
            if self._event is event:
                self._event = None


VisionCall = Callable[[bytes, str], Awaitable[str]]
RequestImage = Callable[[], Awaitable[None]]


def make_litellm_vision_call(
    *,
    base_url: str,
    api_key: str,
    model: str = "vision",
    timeout: float = 25.0,
) -> VisionCall:
    """Create an async vision caller backed by LiteLLM's `vision` model alias."""
    client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0, timeout=timeout)

    async def _call(image_bytes: bytes, question: str) -> str:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        resp = await client.chat.completions.create(
            model=model,
            max_tokens=1024,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }
            ],
        )
        msg = resp.choices[0].message
        text = (msg.content or "").strip()
        if not text:
            text = (getattr(msg, "reasoning_content", None) or "").strip()
        return text or "I could not make out what is in the image."

    return _call


class VisionTool:
    """Implements the `look` LLM function tool backed by `ImageStore`."""

    def __init__(
        self,
        store: ImageStore,
        *,
        vision_call: VisionCall,
        request_image: RequestImage | None = None,
        max_age_seconds: float = DEFAULT_IMAGE_MAX_AGE_SECONDS,
        wait_timeout: float = 2.0,
    ):
        self._store = store
        self._vision_call = vision_call
        self._request_image = request_image
        self._max_age_seconds = max_age_seconds
        self._wait_timeout = wait_timeout

    async def handle_look(self, params: Any):
        args = getattr(params, "arguments", None) or {}
        question = str(args.get("question") or "").strip() or DEFAULT_VISION_PROMPT
        image = self._store.latest_bytes(max_age_seconds=self._max_age_seconds)
        if image is None and self._request_image is not None:
            seq_before = self._store.seq
            await self._request_image()
            image = await self._store.wait_for_new(seq_before, timeout=self._wait_timeout)
        if image is None:
            await params.result_callback({"description": "No camera image is available right now."})
            return
        try:
            description = await self._vision_call(image, question)
        except Exception:
            description = "The vision service is temporarily unavailable."
        await params.result_callback({"description": description})
