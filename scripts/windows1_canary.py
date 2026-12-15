#!/usr/bin/env python3
"""Offline-prepared Windows1 Reachy voice canary: plan by default, no I/O.

Default plan mode validates an explicit JSON file with the repository's own
config validators and prints a redacted plan: no socket, provider request or
child process. Opt-in modes are gated to Windows x64 CPython 3.12 and never
read .env, touch a service/firewall or cut over a LAN.
"""
from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config import Settings, loopback_api_url, model_slug  # noqa: E402  (stdlib-only module)

LOOPBACK_HOST = "127.0.0.1"
CANARY_PORT = 18186
TRANSPORT = "webrtc"
REQUIRED_PIPECAT = "1.14.0"
LOCK_NAME = "requirements.lock.txt"
ROLES = ("stt", "llm", "tts")
ROLE_ENV = {
    "stt": ("STT_BASE_URL", "STT_MODEL"),
    "llm": ("LITELLM_BASE_URL", "LITELLM_MODEL"),
    "tts": ("TTS_HUB_BASE_URL", "TTS_MODEL"),
}
CONFIG_KEYS = frozenset({"roles", "tts"})
TTS_KEYS = frozenset({"instructions", "voice"})


class CanaryError(ValueError):
    """Fail-closed configuration or host-precondition error."""


def active_pins(lock_text: str, *, windows: bool) -> dict[str, str]:
    """Exact pins whose markers are active for the explicit candidate platform."""
    try:
        from packaging.requirements import Requirement
        from packaging.utils import canonicalize_name
    except ImportError as exc:
        raise CanaryError("the selected environment is missing locked dependency packaging") from exc

    pins: dict[str, str] = {}
    for line in lock_text.splitlines():
        text = line.partition("#")[0].strip()
        if not text:
            continue
        req = Requirement(text)
        if req.marker is not None and not req.marker.evaluate({
            "sys_platform": "win32" if windows else "linux",
            "platform_system": "Windows" if windows else "Linux",
            "platform_machine": "AMD64" if windows else "x86_64",
            "python_version": "3.12",
        }):
            continue
        specs = list(req.specifier)
        if req.url or req.extras or len(specs) != 1 or specs[0].operator != "==" or "*" in specs[0].version:
            raise CanaryError("the runtime lock must contain exact package pins")
        name = canonicalize_name(req.name)
        pin = specs[0].version
        if name in pins and pins[name] != pin:
            raise CanaryError("conflicting lock pins")
        pins[name] = pin
    return pins


def parse_config(text: str) -> dict:
    """Validate an explicit JSON plan. No environment, socket or process access."""
    try:
        raw = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CanaryError("configuration must be valid JSON") from exc
    if not isinstance(raw, dict):
        raise CanaryError("configuration must be a JSON object")
    if set(raw) - CONFIG_KEYS:
        raise CanaryError("unknown configuration keys")
    roles = raw.get("roles")
    if not isinstance(roles, dict) or set(roles) != set(ROLES):
        raise CanaryError("roles must contain exactly stt, llm and tts")
    validated: dict[str, dict[str, str]] = {}
    for role in ROLES:
        entry = roles[role]
        if not isinstance(entry, dict) or set(entry) != {"url", "model"}:
            raise CanaryError(f"roles.{role} must contain exactly url and model")
        url, model = entry["url"], entry["model"]
        if not isinstance(url, str) or not isinstance(model, str):
            raise CanaryError(f"roles.{role}.url and .model must be strings")
        try:
            validated[role] = {"url": loopback_api_url(url, ROLE_ENV[role][0]), "model": model_slug(model)}
        except ValueError as exc:
            raise CanaryError(f"roles.{role} requires a literal loopback API root and valid model slug") from exc
    tts = raw.get("tts", {})
    if not isinstance(tts, dict) or set(tts) - TTS_KEYS:
        raise CanaryError("tts supports only instructions and voice")
    for key, value in tts.items():
        if not isinstance(value, str) or not value.strip():
            raise CanaryError(f"tts.{key} must be a nonempty string")
    return {"roles": validated, "tts": tts}


def build_plan() -> dict:
    """Return a plan that carries no local settings or prompts."""
    return {
        "mode": "plan",
        "transport": TRANSPORT,
        "bind": f"{LOOPBACK_HOST}:{CANARY_PORT}",
        "configured_roles": ROLES,
        "compatibility": {"python": "3.12", "pipecat_ai": REQUIRED_PIPECAT, "lock": LOCK_NAME},
    }


def activation_env(config: dict) -> dict[str, str]:
    env = {key: config["roles"][role]["url"] for role, (key, _) in ROLE_ENV.items()}
    for role, (_, key) in ROLE_ENV.items():
        env[key] = config["roles"][role]["model"]
    env.update({
        "PYTHON_DOTENV_DISABLED": "1", "LLM_DIRECT_LOCAL": "1",
        "LITELLM_API_KEY": "local-no-auth", "TTS_INSTRUCTIONS": config["tts"].get("instructions", ""),
        "TTS_VOICE": config["tts"].get("voice", ""),
        "NO_PROXY": "*", "PYTHONNOUSERSITE": "1",
        "OTEL_SDK_DISABLED": "true", "SENTRY_DSN": "",
    })
    return env


def host_preconditions(*, platform_name: str, machine: str, version: tuple[int, int],
                       installed: dict[str, str], lock_pins: dict[str, str]) -> None:
    """Fail-closed Windows x64 / CPython 3.12 / all-active-pins gate."""
    if platform_name != "win32":
        raise CanaryError("activation requires Windows")
    if machine.upper() not in ("AMD64", "X86_64", "X64"):
        raise CanaryError("activation requires x64")
    if version != (3, 12):
        raise CanaryError("activation requires CPython 3.12")
    if lock_pins.get("pipecat-ai") != REQUIRED_PIPECAT or installed.get("pipecat-ai") != REQUIRED_PIPECAT:
        raise CanaryError("activation requires exact Pipecat " + REQUIRED_PIPECAT)
    for name, pin in lock_pins.items():
        if installed.get(name) != pin:
            raise CanaryError("installed package does not match active lock pin")
    if "uvloop" in lock_pins or "colorama" not in lock_pins or "win32-setctime" not in lock_pins:
        raise CanaryError("lock does not express Windows active pins")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True, type=Path, help="explicit offline JSON plan")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-runtime", action="store_true", help="check the Windows interpreter and lock without launching")
    mode.add_argument("--run-foreground", action="store_true", help="gated foreground launch, never a service")
    args = parser.parse_args(argv)

    try:
        config = parse_config(args.config.read_text(encoding="utf-8"))
        env = activation_env(config)
        # Validate Settings against exactly the activation env without
        # unittest.mock: save/clear/update, always restore in finally.
        saved_environ = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        try:
            Settings.from_env()
        finally:
            os.environ.clear()
            os.environ.update(saved_environ)
        if not (args.check_runtime or args.run_foreground):
            json.dump(build_plan(), sys.stdout, indent=2, sort_keys=True)
            sys.stdout.write("\n")
            return 0

        if platform.python_implementation() != "CPython":
            raise CanaryError("activation requires CPython 3.12")
        pins = active_pins((REPO_ROOT / LOCK_NAME).read_text(encoding="utf-8"), windows=True)
        installed = {}
        for name in pins:
            try:
                installed[name] = metadata.version(name)
            except metadata.PackageNotFoundError:
                continue
        host_preconditions(
            platform_name=sys.platform, machine=platform.machine(), version=sys.version_info[:2],
            installed=installed, lock_pins=pins,
        )
        if args.check_runtime:
            print("Windows runtime metadata matches the active lock pins")
            return 0
    except (ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, CanaryError) else "invalid profile, settings or lock"
        print(f"WINDOWS1_CANARY REFUSED: {message}", file=sys.stderr)
        return 2

    command = [sys.executable, str(REPO_ROOT / "bot.py"), "-t", TRANSPORT,
               "--host", LOOPBACK_HOST, "--port", str(CANARY_PORT)]
    os_keys = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE",
               "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA"}
    child_env = {key: value for key, value in os.environ.items() if key.upper() in os_keys}
    child_env.update(env)
    try:
        return subprocess.run(command, cwd=REPO_ROOT, env=child_env, check=False).returncode
    except KeyboardInterrupt:
        return 130
    except OSError:
        print("WINDOWS1_CANARY REFUSED: foreground process could not start", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # main() already converts CanaryError/ValueError/OSError to exit 2.
    raise SystemExit(main())
