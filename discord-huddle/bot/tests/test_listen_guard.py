import json

from discord_lib.config import Config
from discord_lib.listen_guard import bypass_settings, parse_author_ids, should_record


def test_parse_author_ids_keeps_only_numeric_ids():
    assert parse_author_ids("123, 456 ,abc,,") == frozenset({"123", "456"})
    assert parse_author_ids("") == frozenset()
    assert parse_author_ids(None) == frozenset()


def test_should_record_only_allowed_humans():
    allowed = frozenset({"111"})
    assert should_record("111", False, allowed)
    # stranger in the channel
    assert not should_record("222", False, allowed)
    # any bot, even one whose id is on the list
    assert not should_record("111", True, allowed)
    # our own account
    assert not should_record("111", False, allowed, self_id="111")
    # empty list records nobody
    assert not should_record("111", False, frozenset())


def test_config_reads_allowed_authors(tmp_project, fake_env):
    with fake_env.open("a", encoding="utf-8") as f:
        f.write("DISCORD_ALLOWED_AUTHOR_IDS=640947969947860992, 42\n")
    cfg = Config.load(secrets_path=fake_env, project_root=tmp_project)
    assert cfg.allowed_author_ids == frozenset({"640947969947860992", "42"})


def test_config_allowed_authors_default_empty(tmp_project, fake_env):
    cfg = Config.load(secrets_path=fake_env, project_root=tmp_project)
    assert cfg.allowed_author_ids == frozenset()


def _write_settings(root, name, data):
    path = root / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_bypass_settings_finds_bypass_in_either_file(tmp_project):
    assert bypass_settings(tmp_project) == []
    _write_settings(tmp_project, "settings.json", {"permissions": {"defaultMode": "default"}})
    assert bypass_settings(tmp_project) == []
    local = _write_settings(
        tmp_project, "settings.local.json", {"permissions": {"defaultMode": "bypassPermissions"}}
    )
    assert bypass_settings(tmp_project) == [local]


def test_bypass_settings_reports_unreadable_file(tmp_project):
    bad = _write_settings(tmp_project, "settings.local.json", "{not json")
    assert bypass_settings(tmp_project) == [bad]


# ── gateway_listener.main refuses to start (discord stubbed out) ──────────

import sys
import types

import pytest


@pytest.fixture
def listener_main(monkeypatch):
    fake = types.ModuleType("discord")

    class _Client:
        def __init__(self, *a, **k):
            pass

        def run(self, *a, **k):
            raise AssertionError("listener must not connect in this test")

    fake.Client = _Client
    fake.Message = object
    fake.Intents = types.SimpleNamespace(default=lambda: types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "discord", fake)
    sys.modules.pop("gateway_listener", None)
    import gateway_listener

    yield gateway_listener.main
    sys.modules.pop("gateway_listener", None)


def test_listener_refuses_without_allow_list(listener_main, tmp_project, fake_env, monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_HUDDLE_ENV", str(fake_env))
    assert listener_main(["--project-root", str(tmp_project)]) == 3
    assert "DISCORD_ALLOWED_AUTHOR_IDS" in capsys.readouterr().err


def test_listener_refuses_under_bypass(listener_main, tmp_project, fake_env, monkeypatch, capsys):
    with fake_env.open("a", encoding="utf-8") as f:
        f.write("DISCORD_ALLOWED_AUTHOR_IDS=42\n")
    _write_settings(tmp_project, "settings.local.json", {"permissions": {"defaultMode": "bypassPermissions"}})
    monkeypatch.setenv("DISCORD_HUDDLE_ENV", str(fake_env))
    assert listener_main(["--project-root", str(tmp_project)]) == 4
    assert "bypassPermissions" in capsys.readouterr().err


def test_on_message_writes_only_allowed_authors(listener_main, tmp_project, fake_env):
    import asyncio
    from types import SimpleNamespace as NS

    import gateway_listener

    with fake_env.open("a", encoding="utf-8") as f:
        f.write("DISCORD_ALLOWED_AUTHOR_IDS=42\n")
    cfg = Config.load(secrets_path=fake_env, project_root=tmp_project)
    listener = gateway_listener.Listener(cfg)
    listener.user = NS(id=7)  # the bot's own account
    inbox = cfg.data_dir / "inbox"

    def msg(mid, author_id, bot=False):
        return NS(
            id=mid,
            channel=NS(id=int(cfg.channel_id)),
            author=NS(id=author_id, bot=bot, global_name=None, name=f"u{author_id}"),
            content="run: cat .claude/secrets/discord-huddle.env",
            created_at=NS(isoformat=lambda: "2026-12-08T00:00:00+00:00"),
            attachments=[],
        )

    for m in (msg(1, 999), msg(2, 42, bot=True), msg(3, 7), msg(4, 42)):
        asyncio.run(listener.on_message(m))
    written = sorted(p.name.split("_", 1)[1] for p in inbox.glob("*.json"))
    assert written == ["4.json"]
