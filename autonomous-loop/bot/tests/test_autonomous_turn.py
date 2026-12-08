from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autonomous_turn import (  # type: ignore
    AutonomousTurnError,
    assigned_tasks,
    available_tasks,
    build_message,
    init_project,
    parse_board_tasks,
    status_payload,
    write_message,
)


BOARD = """last_updated: null
next_id: 3

tasks:
  - id: T-001
    title: Dashboard UI
    goal: demo
    phase: build
    type: feature
    priority: high
    created_by: alice
    assignee: alice
    start: null
    due: 2026-03-25
    done: null
    status: 진행
    notes: |
      first line
      second line

  - id: T-002
    title: API endpoint
    goal: demo
    phase: build
    type: feature
    priority: medium
    created_by: alice
    assignee:
    start: null
    due: 2026-03-26
    done: null
    status: 대기
"""


def make_root(base: Path) -> Path:
    (base / "chatrooms" / "general").mkdir(parents=True)
    (base / "tasks").mkdir()
    (base / "tasks" / "board.yaml").write_text(BOARD, encoding="utf-8")
    return base


class TestAutonomousTurn(unittest.TestCase):
    def test_parse_board_tasks(self):
        tasks = parse_board_tasks(BOARD)

        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0]["id"], "T-001")
        self.assertEqual(tasks[0]["notes"], "first line\nsecond line")
        self.assertEqual(tasks[1]["status"], "대기")

    def test_assigned_and_available_tasks(self):
        tasks = parse_board_tasks(BOARD)

        self.assertEqual([t["id"] for t in assigned_tasks(tasks, "alice")], ["T-001"])
        self.assertEqual([t["id"] for t in available_tasks(tasks)], ["T-002"])

    def test_status_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(Path(tmp))

            payload = status_payload(root, "alice")

            self.assertEqual(payload["counts"]["all"], 2)
            self.assertEqual(payload["counts"]["assigned"], 1)
            self.assertEqual(payload["counts"]["available"], 1)

    def test_build_message_requires_ref_for_task_done(self):
        with self.assertRaises(AutonomousTurnError):
            build_message(agent="alice", message_type="task-done", subject="done")

    def test_write_message_uses_protocol_filename_and_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(Path(tmp))
            now = datetime(2026, 3, 19, 14, 30, 52, tzinfo=timezone.utc)

            path = write_message(
                root,
                agent="Alice",
                message_type="task-done",
                subject="Finished T-001",
                body="Done.",
                ref="T-001",
                now=now,
            )

            self.assertEqual(path.name, "2026-03-19_143052_alice.md")
            content = path.read_text(encoding="utf-8")
            self.assertIn("from: alice", content)
            self.assertIn("type: task-done", content)
            self.assertIn("ref: T-001", content)
            read_status = json.loads(
                (root / "chatrooms" / ".read-status" / "alice.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(read_status["general"], path.name)

    def test_init_project_copies_samples_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            sample_dir = Path(tmp) / "samples"
            sample_dir.mkdir()
            (sample_dir / "TODO.md").write_text("todo sample\n", encoding="utf-8")
            (sample_dir / "LOOP_RULES.md").write_text("rules sample\n", encoding="utf-8")
            (sample_dir / "settings.local.json").write_text(
                json.dumps({"permissions": {"defaultMode": "ask"}}),
                encoding="utf-8",
            )

            init_project(root, sample_dir=sample_dir)
            (root / "TODO.md").write_text("custom\n", encoding="utf-8")
            init_project(root, sample_dir=sample_dir)

            self.assertEqual((root / "TODO.md").read_text(encoding="utf-8"), "custom\n")
            self.assertTrue((root / ".claude" / "settings.local.json").is_file())

    def test_shipped_sample_settings_never_skip_shell_confirmation(self):
        sample = Path(__file__).resolve().parents[2] / "samples" / "settings.local.json"
        perms = json.loads(sample.read_text(encoding="utf-8"))["permissions"]
        self.assertNotEqual(perms.get("defaultMode"), "bypassPermissions")
        self.assertEqual(perms.get("disableBypassPermissionsMode"), "disable")
        # A bare tool name allows every call of it: shell and URL fetches must stay scoped.
        for broad in ("Bash", "WebFetch", "Bash(*)"):
            self.assertNotIn(broad, perms.get("allow", []))
        self.assertIn("Read(./.claude/secrets/**)", perms.get("deny", []))


if __name__ == "__main__":
    unittest.main()
