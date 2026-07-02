#!/usr/bin/env python3
"""Helpers for running autonomous-loop inside system-agents projects.

The skill still decides and performs the real work. This module provides small,
testable mechanics for project bootstrap, board inspection, and protocol-safe
chatroom messages so the loop can cooperate with `round_loop.py` and
`turn_bot.py`.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


TASK_TYPES_NEED_REF = {"task-update", "task-done", "task-claim"}
SAFE_AVAILABLE_STATUSES = {"", "대기", "pending", "todo", "open"}
DEFAULT_ROOM = "general"


class AutonomousTurnError(RuntimeError):
    """Raised when the helper cannot complete a requested operation."""


def find_project_root(start: Path | None = None) -> Path:
    """Find a system-agents project root from the current directory upward."""

    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "chatrooms").is_dir() and (candidate / "tasks").is_dir():
            return candidate
    raise AutonomousTurnError(
        "system-agents project root not found. Run from a project containing "
        "chatrooms/ and tasks/."
    )


def find_sample_dir(root: Path, script_path: Path | None = None) -> Path:
    """Locate autonomous-loop samples in either installed or source layout."""

    script_path = (script_path or Path(__file__)).resolve()
    candidates = [
        root / "plugins" / "autonomous-loop" / "samples",
        script_path.parent.parent / "samples",
    ]
    for candidate in candidates:
        if (candidate / "TODO.md").is_file() and (candidate / "LOOP_RULES.md").is_file():
            return candidate
    raise AutonomousTurnError(
        "autonomous-loop samples not found. Expected plugins/autonomous-loop/"
        "samples/ in an installed project, or ../samples/ beside this script."
    )


def _copy_sample(src: Path, dest: Path, force: bool) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        return f"kept: {dest}"
    shutil.copyfile(src, dest)
    return f"written: {dest}"


def init_project(root: Path, force: bool = False, sample_dir: Path | None = None) -> list[str]:
    """Copy local loop samples into the project root.

    Existing files are preserved unless `force` is true.
    """

    samples = sample_dir or find_sample_dir(root)
    operations = [
        (samples / "TODO.md", root / "TODO.md"),
        (samples / "LOOP_RULES.md", root / "LOOP_RULES.md"),
        (samples / "settings.local.json", root / ".claude" / "settings.local.json"),
    ]

    results: list[str] = []
    for src, dest in operations:
        if not src.is_file():
            raise AutonomousTurnError(f"sample file missing: {src}")
        results.append(_copy_sample(src, dest, force=force))
    return results


def _parse_scalar(value: str):
    value = value.strip()
    if value in {"", "null", "None", "~"}:
        return None
    if (
        len(value) >= 2
        and value[0] == value[-1]
        and value[0] in {"'", '"'}
    ):
        return value[1:-1]
    return value


def _parse_key_value(text: str) -> tuple[str, object] | None:
    if ":" not in text:
        return None
    key, value = text.split(":", 1)
    key = key.strip()
    if not key:
        return None
    return key, _parse_scalar(value)


def parse_board_tasks(text: str) -> list[dict[str, object]]:
    """Parse the simple task-list subset used by tasks/board.yaml.

    The template already depends on PyYAML, but autonomous-loop deliberately
    stays stdlib-only. This parser is intentionally narrow: it reads top-level
    `tasks:` entries with scalar fields and basic block scalar notes.
    """

    tasks: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    in_tasks = False
    block_key: str | None = None
    block_lines: list[str] = []

    def finish_block() -> None:
        nonlocal block_key, block_lines
        if current is not None and block_key is not None:
            current[block_key] = "\n".join(block_lines).rstrip()
        block_key = None
        block_lines = []

    def finish_task() -> None:
        nonlocal current
        finish_block()
        if current is not None:
            tasks.append(current)
        current = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\n")
        stripped = line.strip()

        if not in_tasks:
            if stripped == "tasks:":
                in_tasks = True
            continue

        if line.startswith("  - "):
            finish_task()
            current = {}
            parsed = _parse_key_value(line[4:])
            if parsed:
                key, value = parsed
                current[key] = value
            continue

        if current is None:
            continue

        if block_key is not None:
            if line.startswith("      ") or stripped == "":
                block_lines.append(line[6:] if line.startswith("      ") else "")
                continue
            finish_block()

        if line.startswith("    "):
            parsed = _parse_key_value(line[4:])
            if parsed is None:
                continue
            key, value = parsed
            if value in {"|", ">"}:
                block_key = key
                block_lines = []
            else:
                current[key] = value

    finish_task()
    return tasks


def load_board_tasks(root: Path) -> list[dict[str, object]]:
    board = root / "tasks" / "board.yaml"
    if not board.is_file():
        raise AutonomousTurnError(f"board not found: {board}")
    return parse_board_tasks(board.read_text(encoding="utf-8"))


def _norm(value: object) -> str:
    return str(value or "").strip().lower()


def assigned_tasks(tasks: Iterable[dict[str, object]], agent: str) -> list[dict[str, object]]:
    expected = _norm(agent)
    return [task for task in tasks if _norm(task.get("assignee")) == expected]


def available_tasks(tasks: Iterable[dict[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for task in tasks:
        status = _norm(task.get("status"))
        assignee = _norm(task.get("assignee"))
        if status in SAFE_AVAILABLE_STATUSES and not assignee:
            out.append(task)
    return out


def status_payload(root: Path, agent: str) -> dict[str, object]:
    tasks = load_board_tasks(root)
    return {
        "agent": agent,
        "assigned": assigned_tasks(tasks, agent),
        "available": available_tasks(tasks),
        "counts": {
            "all": len(tasks),
            "assigned": len(assigned_tasks(tasks, agent)),
            "available": len(available_tasks(tasks)),
        },
    }


def normalize_agent_name(agent: str) -> str:
    safe = re.sub(r"[^a-z0-9_-]+", "-", agent.strip().lower())
    safe = safe.strip("-_")
    if not safe:
        raise AutonomousTurnError("agent name is empty after normalization")
    return safe


def build_message(
    *,
    agent: str,
    message_type: str,
    subject: str,
    body: str = "",
    to: str = "all",
    ref: str | None = None,
    fields: dict[str, str] | None = None,
    now: datetime | None = None,
) -> str:
    if message_type in TASK_TYPES_NEED_REF and not ref:
        raise AutonomousTurnError(f"{message_type} requires --ref T-NNN")

    now = now or datetime.now(timezone.utc)
    lines = [
        "---",
        f"from: {normalize_agent_name(agent)}",
        f"to: {to}",
        f"time: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"type: {message_type}",
        f"subject: {subject}",
    ]
    if ref:
        lines.append(f"ref: {ref}")
    for key, value in (fields or {}).items():
        if value != "":
            lines.append(f"{key}: {value}")
    lines.extend(["---", "", body])
    return "\n".join(lines).rstrip() + "\n"


def _message_path(root: Path, room: str, agent: str, now: datetime) -> Path:
    room_dir = root / "chatrooms" / room
    base_agent = normalize_agent_name(agent)
    timestamp = now.strftime("%Y-%m-%d_%H%M%S")
    candidate = room_dir / f"{timestamp}_{base_agent}.md"
    suffix = 2
    while candidate.exists():
        candidate = room_dir / f"{timestamp}_{base_agent}-{suffix}.md"
        suffix += 1
    return candidate


def write_message(
    root: Path,
    *,
    agent: str,
    message_type: str,
    subject: str,
    body: str = "",
    room: str = DEFAULT_ROOM,
    to: str = "all",
    ref: str | None = None,
    fields: dict[str, str] | None = None,
    now: datetime | None = None,
) -> Path:
    now = now or datetime.now(timezone.utc)
    content = build_message(
        agent=agent,
        message_type=message_type,
        subject=subject,
        body=body,
        to=to,
        ref=ref,
        fields=fields,
        now=now,
    )
    path = _message_path(root, room, agent, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    update_read_status(root, normalize_agent_name(agent), room, path.name)
    return path


def update_read_status(root: Path, agent: str, room: str, filename: str) -> Path:
    status_dir = root / "chatrooms" / ".read-status"
    status_dir.mkdir(parents=True, exist_ok=True)
    path = status_dir / f"{agent}.json"

    status: dict[str, str] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                status = {str(k): str(v) for k, v in loaded.items()}
        except json.JSONDecodeError:
            status = {}

    status[room] = filename
    path.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _parse_fields(items: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise AutonomousTurnError(f"--field must be key=value: {item}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", key):
            raise AutonomousTurnError(f"invalid field name: {key}")
        fields[key] = value.strip()
    return fields


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="autonomous_turn")
    parser.add_argument("--root", help="system-agents project root")

    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="copy TODO/LOOP_RULES/local settings samples")
    init.add_argument("--force", action="store_true", help="overwrite existing files")

    status = sub.add_parser("status", help="print board status for an agent")
    status.add_argument("--agent", required=True)

    send = sub.add_parser("send", help="append a protocol chatroom message")
    send.add_argument("--agent", required=True)
    send.add_argument("--type", required=True, dest="message_type")
    send.add_argument("--subject", required=True)
    send.add_argument("--body", default="")
    send.add_argument("--room", default=DEFAULT_ROOM)
    send.add_argument("--to", default="all")
    send.add_argument("--ref")
    send.add_argument("--field", action="append", default=[])

    turn_end = sub.add_parser("turn-end", help="append a turn-end message")
    turn_end.add_argument("--agent", required=True)
    turn_end.add_argument("--subject", default="Turn ended")
    turn_end.add_argument("--body", default="")
    turn_end.add_argument("--room", default=DEFAULT_ROOM)

    return parser


def _resolve_root(raw: str | None) -> Path:
    if raw:
        return Path(raw).resolve()
    return find_project_root()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = _resolve_root(args.root)
        if args.command == "init":
            for line in init_project(root, force=args.force):
                print(line)
            return 0

        if args.command == "status":
            print(json.dumps(status_payload(root, args.agent), ensure_ascii=False, indent=2))
            return 0

        if args.command == "send":
            path = write_message(
                root,
                agent=args.agent,
                message_type=args.message_type,
                subject=args.subject,
                body=args.body,
                room=args.room,
                to=args.to,
                ref=args.ref,
                fields=_parse_fields(args.field),
            )
            print(path)
            return 0

        if args.command == "turn-end":
            path = write_message(
                root,
                agent=args.agent,
                message_type="turn-end",
                subject=args.subject,
                body=args.body,
                room=args.room,
            )
            print(path)
            return 0

    except AutonomousTurnError as exc:
        print(f"autonomous_turn: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
