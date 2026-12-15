"""
The whole agent loop of a chat answer, saved as one JSON file for the trajectory eval (AID-121, AID-124).

    AGENT_TRAJECTORY_DIR=data/agentic/trajectories   # unset (default): nothing is saved

The chat writes `<dir>/<chat id>/<message id>.json` once the answer and its claim check are done: the question as sent, the
history, the agent's transcript (`AgentRun.transcript`: instructions, tool schemas, and per model call the input it
was sent, its output, usage and time, and every tool result whole), the raw and the numbered answer. A chat is one folder, one
file per answer. The images the agent looked at go beside it, `<dir>/<chat id>/<message id>/<hash>.png`, each written
once and named in the JSON by its path from the chat's folder.
"""

import base64
import hashlib
import json
import os
from pathlib import Path

ENV = "AGENT_TRAJECTORY_DIR"
_PNG = "data:image/png;base64,"
BACKEND_DIR = Path(__file__).resolve().parents[2]


def trajectory_dir() -> Path | None:
    """The folder answers are saved in (relative to backend/), or None when saving is off."""
    value = os.getenv(ENV, "").strip()
    if not value:
        return None
    folder = Path(value)
    return folder if folder.is_absolute() else BACKEND_DIR / folder


def save_trajectory(root: Path, session_id: str, message_id: int, record: dict) -> Path:
    """Write `record` as `<root>/<session_id>/<message_id>.json`, its PNG data URLs as files in `.../<message_id>/`."""
    folder = root / session_id
    images = folder / str(message_id)

    def unpack(value):
        if isinstance(value, dict):
            return {key: unpack(item) for key, item in value.items()}
        if isinstance(value, list):
            return [unpack(item) for item in value]
        if isinstance(value, str) and value.startswith(_PNG):
            data = base64.b64decode(value[len(_PNG):])
            path = images / f"{hashlib.sha1(data).hexdigest()[:16]}.png"
            if not path.exists():
                images.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return f"file:{path.relative_to(folder)}"
        return value

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{message_id}.json"
    path.write_text(json.dumps(unpack(record), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return path
