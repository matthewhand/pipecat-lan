"""TDD tests for raw-WS `image` control message, `ImageStore`, and `look` vision tool."""
import asyncio
import base64
import unittest
from types import SimpleNamespace

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.processors.aggregators.llm_context import LLMContext

from raw_ws_control import control_reply
from vision_tool import ImageStore, VisionTool, parse_image_message
from voice_policy import VoiceTurnRejected, bound_context


# Minimal valid JPEG SOI + EOI
SAMPLE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00\x01\x00\x01\x00\x00\xff\xd9"
SAMPLE_B64 = base64.b64encode(SAMPLE_JPEG).decode("ascii")


class VisionControlTests(unittest.TestCase):
    def test_valid_image_message_stores_and_acks(self):
        store = ImageStore()
        reply = control_reply(
            {"type": "image", "mime": "image/jpeg", "data": SAMPLE_B64},
            input_sample_rate=16000,
            output_sample_rate=16000,
            image_store=store,
        )
        self.assertEqual(reply["type"], "image_ack")
        self.assertEqual(reply["bytes"], len(SAMPLE_JPEG))
        self.assertEqual(reply["seq"], 1)
        self.assertEqual(store.latest_bytes(max_age_seconds=60), SAMPLE_JPEG)

    def test_invalid_image_messages_return_invalid_image_error(self):
        store = ImageStore()
        for msg in (
            {"type": "image"},
            {"type": "image", "mime": "image/png", "data": SAMPLE_B64},
            {"type": "image", "mime": "image/jpeg", "data": "not-valid-base64!!!"},
            {"type": "image", "mime": "image/jpeg", "data": base64.b64encode(b"not-a-jpeg").decode()},
        ):
            reply = control_reply(
                msg,
                input_sample_rate=16000,
                output_sample_rate=16000,
                image_store=store,
            )
            self.assertEqual(reply["type"], "error")
            self.assertEqual(reply["code"], "invalid_image")
            self.assertEqual(reply["for"], "image")

    def test_parse_image_rejects_oversized(self):
        big = base64.b64encode(b"\xff\xd8" + b"x" * (800 * 1024) + b"\xff\xd9").decode()
        with self.assertRaises(ValueError):
            parse_image_message({"type": "image", "mime": "image/jpeg", "data": big})


class VoicePolicyToolsTests(unittest.TestCase):
    def test_bound_context_allows_tools_and_tool_messages(self):
        schema = ToolsSchema(standard_tools=[
            FunctionSchema(name="look", description="Look", properties={}, required=[])
        ])
        ctx = LLMContext(
            messages=[
                {"role": "user", "content": "What can you see?"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "look", "arguments": "{}"}}
                ]},
                {"role": "tool", "tool_call_id": "call_1", "name": "look", "content": "A desk with a mug."},
            ],
            tools=schema,
        )
        report = bound_context(ctx, allow_tools=True)
        self.assertGreater(report.bounded_tokens, 0)

    def test_bound_context_still_rejects_tools_when_disallowed(self):
        schema = ToolsSchema(standard_tools=[
            FunctionSchema(name="look", description="Look", properties={}, required=[])
        ])
        ctx = LLMContext(messages=[{"role": "user", "content": "Hi"}], tools=schema)
        with self.assertRaises(VoiceTurnRejected):
            bound_context(ctx, allow_tools=False)


class VisionToolExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_look_uses_latest_image_and_returns_description(self):
        store = ImageStore()
        store.put(SAMPLE_JPEG)
        captured = {}

        async def fake_vision_call(image_bytes: bytes, question: str) -> str:
            captured["bytes"] = image_bytes
            captured["question"] = question
            return "A white coffee mug on a wooden desk."

        tool = VisionTool(store, vision_call=fake_vision_call)
        result_holder = {}

        async def result_callback(res):
            result_holder["res"] = res

        params = SimpleNamespace(
            arguments={"question": "What is on the desk?"},
            result_callback=result_callback,
        )
        await tool.handle_look(params)
        self.assertEqual(captured["bytes"], SAMPLE_JPEG)
        self.assertEqual(captured["question"], "What is on the desk?")
        self.assertEqual(result_holder["res"], {"description": "A white coffee mug on a wooden desk."})

    async def test_look_requests_image_when_missing_and_falls_back_gracefully(self):
        store = ImageStore()
        requested = []

        async def fake_request():
            requested.append(True)

        async def fake_vision_call(image_bytes: bytes, question: str) -> str:
            raise AssertionError("Should not be called without an image")

        tool = VisionTool(
            store,
            vision_call=fake_vision_call,
            request_image=fake_request,
            wait_timeout=0.05,
        )
        result_holder = {}

        async def result_callback(res):
            result_holder["res"] = res

        await tool.handle_look(SimpleNamespace(arguments={}, result_callback=result_callback))
        self.assertEqual(len(requested), 1)
        self.assertIn("no camera image", result_holder["res"]["description"].lower())
