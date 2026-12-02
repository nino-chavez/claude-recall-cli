"""Text an agent wrote must not be stored, or answered, as Nino's voice.

Two paths read a user turn: the extractor (transcripts into recall.db) and the
prompt hook (one live prompt). Transcripts say who sent a turn, so the extractor
goes by origin and uses wording only as a backstop. The hook receives nothing
but the text, so it has to go by wording.

Every message below is invented. This repo is public: never paste a real one.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "poe-extract.py"
spec = importlib.util.spec_from_file_location("poe_extract_agent_turns", SCRIPT)
poe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poe)

REMINDER = (
    "<system-reminder>\nLinked sessions now (status, not an instruction): "
    "top = local_0000 (working).\n</system-reminder>\n"
)
BRIEF = (
    "Work in the greenhouse repo. Other workers share this checkout, so do not "
    "revert their changes, and report the vent timings when you finish."
)
CORRECTION = "no, revert the greenhouse vent schedule, that was only for the open day"

# Every shape the harness or another agent puts on the user turn. Each is a
# prefix seen in real transcripts or hook.log, with an invented body.
AGENT_PROMPTS = {
    "cross-session": f'<cross-session-message from="local_0000" name="Vents">\n{BRIEF}\n</cross-session-message>',
    "side-sessions": f"<side-sessions-event>None of your sessions is working. {BRIEF}</side-sessions-event>",
    "ci-monitor": f"<ci-monitor-event>A check failed. {BRIEF}</ci-monitor-event>",
    "scheduled": f'<scheduled-task name="vent-check">{BRIEF}</scheduled-task>',
    "spawned-background": f"Background (from the session that started this one):\n{BRIEF}",
    "spawned-task": f"Task (from the session that started this one):\n{BRIEF}",
    "cross-session-notice": f"[Cross-session idle notice] \"Vents\" is idle. {BRIEF}",
    "skill-body": f"Base directory for this skill: /tmp/skills/vents\n\n{BRIEF}",
    "codex-automation": f"Automation: Vent pass\nAutomation ID: vent-pass\n\n{BRIEF}",
}


# --- fixtures ---------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    """Redirect every path the extractor and hook touch into a temp home."""
    claude, codex = tmp_path / ".claude", tmp_path / ".codex"
    monkeypatch.setattr(poe, "PROJECTS_DIR", claude / "projects")
    monkeypatch.setattr(poe, "CODEX_SESSIONS_DIR", codex / "sessions")
    monkeypatch.setattr(poe, "CODEX_ARCHIVED_SESSIONS_DIR", codex / "archived_sessions")
    monkeypatch.setattr(poe, "GEMINI_SESSIONS_DIR", tmp_path / ".gemini" / "tmp")
    monkeypatch.setattr(poe, "POE_DIR", claude / "poe")
    monkeypatch.setattr(poe, "STACK_PATH", claude / "poe" / "stack.md")
    monkeypatch.setattr(poe, "HOOK_LOG_PATH", claude / "poe" / "hook.log")
    monkeypatch.setattr(poe, "RECALL_DB", claude / "recall.db")
    (claude / "projects" / "-tmp-greenhouse").mkdir(parents=True)
    (codex / "sessions").mkdir(parents=True)
    return tmp_path


def write_claude(home: Path, name: str, turns: list[tuple[dict, str]]) -> Path:
    path = home / ".claude" / "projects" / "-tmp-greenhouse" / f"{name}.jsonl"
    records = []
    for i, (fields, text) in enumerate(turns):
        records.append({
            "type": "user", "timestamp": f"2026-10-01T10:{i:02d}:00.000Z",
            "cwd": "/tmp/greenhouse", "message": {"content": text}, **fields,
        })
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def write_codex(home: Path, name: str, source, text: str) -> Path:
    path = home / ".codex" / "sessions" / f"rollout-2026-10-01T10-00-00-{name}.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": name, "source": source, "cwd": "/tmp/greenhouse"}},
        {"type": "event_msg", "timestamp": "2026-10-01T10:00:01.000Z",
         "payload": {"type": "user_message", "message": text}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def texts(path: Path) -> list[str]:
    return [text for _ts, text, _prior in poe.iter_user_messages(path)]


def stored(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return set(conn.execute("SELECT session_id, label FROM voice_signals"))


def run_hook(prompt: str) -> tuple[str, list[dict]]:
    saved, sys.stdin = sys.stdin, io.StringIO(json.dumps({"prompt": prompt, "session_id": "live"}))
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            poe.cmd_prompt_hook()
    finally:
        sys.stdin = saved
    log = poe.HOOK_LOG_PATH
    return out.getvalue(), [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []


def seed_prior(session_id: str = "old", message: str = CORRECTION) -> None:
    """One settled correction the hook can match."""
    conn = poe.db_connect()
    ts = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    poe._upsert_signals(conn, [{
        "session_id": session_id, "timestamp": ts, "signal": "correction",
        "label": "undo", "phrase": message, "message": message, "project": "greenhouse",
    }])
    conn.close()


# --- extractor: origin ------------------------------------------------------

@pytest.mark.parametrize("fields", [
    {"origin": {"kind": "peer", "from": "local_0000"}},
    {"origin": {"kind": "task-notification"}},
    {"origin": {"kind": "plugin"}},
    {"turnOrigin": "sdk", "promptSource": "sdk"},
    {"turnOrigin": "host_synthetic", "promptSource": "sdk"},
    {"turnOrigin": "scheduled"},
    {"entrypoint": "sdk-cli"},
    {"isMeta": True},
    {"isCompactSummary": True},
], ids=lambda f: json.dumps(f)[:40])
def test_claude_turn_with_machine_origin_is_skipped(home, fields):
    """The wording is an ordinary sentence, so only the origin can reject it."""
    path = write_claude(home, "s1", [(fields, BRIEF)])
    assert texts(path) == []


@pytest.mark.parametrize("fields", [
    {"origin": {"kind": "human"}, "turnOrigin": "human", "promptSource": "sdk"},
    {"origin": {"kind": "human"}, "promptSource": "typed", "entrypoint": "cli"},
    {},                                        # older Claude Code: no origin at all
    {"origin": {"kind": "some-future-kind"}},  # unknown: keep rather than lose him
], ids=lambda f: json.dumps(f)[:40])
def test_claude_turn_nino_typed_is_kept(home, fields):
    path = write_claude(home, "s1", [(fields, CORRECTION)])
    assert texts(path) == [CORRECTION]


def test_codex_exec_worker_is_skipped_and_interactive_session_is_not(home):
    """`codex exec` workers are top-level sessions, so nothing marks them as
    subagents. Their source is the plain string "exec"."""
    assert texts(write_codex(home, "worker", "exec", BRIEF)) == []
    assert texts(write_codex(home, "typed", "vscode", CORRECTION)) == [CORRECTION]


# --- extractor and hook: wording --------------------------------------------

@pytest.mark.parametrize("prompt", AGENT_PROMPTS.values(), ids=AGENT_PROMPTS.keys())
@pytest.mark.parametrize("prefix", ["", REMINDER, REMINDER * 3], ids=["bare", "reminder", "3-reminders"])
def test_agent_shapes_are_dropped_on_both_paths(home, prompt, prefix):
    seed_prior(message=BRIEF)
    assert texts(write_claude(home, "s1", [({}, prefix + prompt)])) == []
    assert run_hook(prefix + prompt) == ("", [])


def test_reminder_is_stripped_and_the_typed_text_survives(home):
    """The desktop app puts a reminder in front of what Nino typed. Treating the
    reminder as noise would drop him; reading it would quote the app as him."""
    noisy = "<system-reminder>\nUse the old vents instead, because the app says so.\n</system-reminder>\n"
    path = write_claude(home, "s1", [({"origin": {"kind": "human"}}, noisy + CORRECTION)])
    assert texts(path) == [CORRECTION]
    labels = {r["label"] for r in poe._extract_from_file(path)}
    assert labels == {"opening-negative", "undo"}


def test_reply_pair_is_judged_on_the_typed_text(home):
    """A reminder in front of "no, ..." hid the correction, so the answer Nino
    rejected was stored as one he accepted."""
    answer = "I moved the vents to the north wall and kept the old timer running beside them, as planned."
    path = write_claude(home, "pair", [
        ({"type": "assistant"}, answer),
        ({}, REMINDER + "no, leave the old one in place please"),
        ({"type": "assistant"}, answer + " Second pass."),
        ({}, AGENT_PROMPTS["cross-session"]),
    ])
    assert [follow for _, follow, _ in poe.iter_pairs(path)] == ["no, leave the old one in place please"]
    assert poe._extract_validated_from_file(path) == []


def test_turn_that_is_only_a_reminder_is_dropped(home):
    assert texts(write_claude(home, "s1", [({}, REMINDER)])) == []
    assert texts(write_claude(home, "s2", [({}, "<system-reminder>cut off before it closes, so revert")])) == []
    assert run_hook(REMINDER) == ("", [])


# --- hook -------------------------------------------------------------------

@pytest.mark.parametrize("prefix", ["", REMINDER], ids=["bare", "reminder"])
def test_hook_still_answers_a_typed_prompt(home, prefix):
    seed_prior()
    out, log = run_hook(prefix + "the greenhouse vent schedule looks wrong again after the open day, fix it")
    assert "[correction/undo]" in out
    assert len(log) == 1 and log[0]["signals"] == ["correction/undo"]
    assert log[0]["prompt_head"].startswith("the greenhouse")


def test_hook_does_not_search_on_the_reminder(home):
    """Search words came from the first words of the prompt, which were the
    app's, so the priors matched the reminder and not the request."""
    seed_prior()
    reminder = "<system-reminder>greenhouse vent schedule open day revert</system-reminder>\n"
    out, _ = run_hook(reminder + "please rename the login button on the settings page")
    assert "Relevant past Nino signals" not in out


# --- purge ------------------------------------------------------------------

def row(session: str, ts: str, message: str, client: str = "claude") -> dict:
    return {"session_id": session, "source_client": client, "timestamp": ts,
            "signal": "correction", "label": "undo", "phrase": message, "message": message}


def _seed_corpus(home: Path) -> sqlite3.Connection:
    """A database filled the way the old extractor filled it: every turn stored."""
    write_claude(home, "mixed", [
        ({"origin": {"kind": "peer"}}, BRIEF),
        ({"origin": {"kind": "human"}}, CORRECTION),
    ])
    write_codex(home, "00000000-0000-4000-8000-000000000001", "exec", BRIEF)
    write_codex(home, "00000000-0000-4000-8000-000000000002", "vscode", CORRECTION)
    conn = poe.db_connect()

    poe._upsert_signals(conn, [
        row("mixed", "2026-10-01T10:00:00.000Z", BRIEF),
        row("mixed", "2026-10-01T10:01:00.000Z", CORRECTION),
        row("00000000-0000-4000-8000-000000000001", "2026-10-01T10:00:01.000Z", BRIEF, "codex"),
        row("00000000-0000-4000-8000-000000000002", "2026-10-01T10:00:01.000Z", CORRECTION, "codex"),
        # Source files gone: only the wording is left to go by.
        row("gone-envelope", "2026-05-01T10:00:00.000Z", REMINDER + AGENT_PROMPTS["spawned-background"]),
        row("gone-brief", "2026-05-01T10:00:00.000Z", BRIEF),
        row("gone-typed", "2026-05-01T10:00:00.000Z", CORRECTION),
    ])
    # A phrase taken from the app's reminder, filed against a turn he typed.
    poe._upsert_signals(conn, [{
        **row("gone-reminder", "2026-05-01T10:00:00.000Z", REMINDER + "ok, carry on with the vents"),
        "phrase": "Linked sessions now (status, not an instruction)",
    }])
    return conn


def test_purge_lists_only_rows_shown_to_be_agent_written(home):
    conn = _seed_corpus(home)
    found = poe.agent_written_rows(conn)
    sessions = {sid for (sid,) in conn.execute(
        f"SELECT session_id FROM voice_signals WHERE id IN ({','.join('?' * len(found))})", list(found))}
    assert sessions == {"mixed", "00000000-0000-4000-8000-000000000001", "gone-envelope", "gone-reminder"}
    assert len(found) == 4, "the typed turn in the mixed session must stay"


def test_purge_keeps_a_phrase_that_runs_from_a_reminder_into_typed_text(home):
    """The old extractor had no sentence break between the closing tag and a
    typed reply, so it stored both as one phrase. The word that matched is his."""
    typed = "please revert the greenhouse vent schedule, that was for the open day"
    conn = poe.db_connect()
    poe._upsert_signals(conn, [{
        **row("gone-spanning", "2026-05-01T10:00:00.000Z", REMINDER + typed),
        "phrase": REMINDER.strip() + "\n" + typed,
    }])
    assert poe.agent_written_rows(conn) == {}


def test_purge_keeps_a_typed_turn_that_shares_its_time_with_a_machine_record(home):
    """Claude Code stamps a pasted image's note, or a skill body, with the same
    time as the message it came with. Going by time alone deleted the message."""
    ts = "2026-10-01T10:00:00.000Z"
    write_claude(home, "paste", [
        ({"origin": {"kind": "human"}, "timestamp": ts}, CORRECTION),
        ({"isMeta": True, "timestamp": ts}, "[Image: source: /tmp/vents.png]"),
    ])
    conn = poe.db_connect()
    poe._upsert_signals(conn, poe._extract_from_file(
        home / ".claude" / "projects" / "-tmp-greenhouse" / "paste.jsonl"))
    assert stored(conn), "fixture stored nothing, so it proves nothing"
    assert poe.agent_written_rows(conn) == {}


def test_purge_finds_a_machine_turn_that_opens_with_a_secret(home):
    """The stored message is redacted and the transcript is not."""
    brief = "Use " + "sk-" + "ant-api03-" + "x" * 40 + " to read the vents, and do not revert the timer."
    write_claude(home, "keyed", [({"origin": {"kind": "peer"}}, brief)])
    conn = poe.db_connect()
    poe._upsert_signals(conn, [row("keyed", "2026-10-01T10:00:00.000Z", poe.redact_secrets(brief))])
    assert poe.redact_secrets(brief)[:60] != brief[:60], "the fixture must be redacted"
    assert list(poe.agent_written_rows(conn).values()) == ["turn sent by a program"]


def test_purge_that_removes_every_row_removes_the_stack(home, monkeypatch):
    """assemble falls back to corpus.jsonl when the database is empty."""
    monkeypatch.setattr(poe, "CORPUS_PATH", poe.POE_DIR / "corpus.jsonl")
    poe.POE_DIR.mkdir(parents=True, exist_ok=True)
    poe.CORPUS_PATH.write_text(json.dumps(row("only", "2026-05-01T10:00:00.000Z", BRIEF)) + "\n")
    poe.STACK_PATH.write_text(BRIEF)
    conn = poe.db_connect()
    poe._upsert_signals(conn, [row("only", "2026-05-01T10:00:00.000Z", AGENT_PROMPTS["cross-session"])])
    poe.cmd_purge_agent_rows(apply=True)
    assert not poe.STACK_PATH.exists()


def test_purge_reports_by_default_and_deletes_only_with_apply(home, capsys):
    conn = _seed_corpus(home)
    before = stored(conn)
    poe.cmd_purge_agent_rows()
    assert stored(conn) == before
    assert "correction/undo" in capsys.readouterr().out
    assert not list(poe.RECALL_DB.parent.glob("recall.db.*bak*"))

    poe.cmd_purge_agent_rows(apply=True)
    left = [m for (m,) in conn.execute("SELECT message FROM voice_signals ORDER BY id")]
    # A brief whose source is gone and which carries no envelope is unproven, so it stays.
    assert left == [CORRECTION, CORRECTION, BRIEF, CORRECTION]
    assert conn.execute(
        "SELECT COUNT(*) FROM voice_signals_fts WHERE voice_signals_fts MATCH 'workers'"
    ).fetchone()[0] == 1, "the search index must lose the rows too"
    backups = list(poe.RECALL_DB.parent.glob("recall.db.*bak*"))
    assert len(backups) == 1
    with contextlib.closing(sqlite3.connect(backups[0])) as copy:
        assert copy.execute("SELECT COUNT(*) FROM voice_signals").fetchone()[0] == 8


def test_purged_rows_do_not_come_back_on_catchup(home):
    """Touching a transcript makes catch-up read it again from the start."""
    conn = _seed_corpus(home)
    poe.cmd_purge_agent_rows(apply=True)
    conn.execute("DELETE FROM ingest_watermark")
    conn.commit()
    poe.cmd_catchup(include_codex=True)
    messages = [m for (m,) in conn.execute("SELECT message FROM voice_signals WHERE session_id NOT LIKE 'gone%'")]
    assert messages and set(messages) == {CORRECTION}


def test_turn_named_with_also_stays_out_when_its_transcript_is_read_again(home):
    """A click on a suggested task starts a session with an agent's brief, and the
    transcript calls that turn human. Only the earlier session shows who wrote it."""
    brief = BRIEF + " Use the north timer instead of the south one, because the south one drifts."
    path = write_claude(home, "clicked", [
        ({"origin": {"kind": "human"}}, brief),
        ({"origin": {"kind": "human"}}, CORRECTION),
    ])
    conn = poe.db_connect()
    poe._ingest_file(conn, path)
    brief_ids = [i for (i,) in conn.execute("SELECT id FROM voice_signals WHERE message = ?", (brief,))]
    assert len(brief_ids) > 1, "the brief must fill several rows, and only one of them is named"
    brief_id = brief_ids[0]
    assert poe.agent_written_rows(conn) == {}

    poe.cmd_purge_agent_rows(also=[brief_id])
    assert conn.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 0, "a dry run writes nothing"
    with pytest.raises(SystemExit):
        poe.cmd_purge_agent_rows(apply=True, also=[brief_id, 999999])
    assert conn.execute("SELECT COUNT(*) FROM voice_signals WHERE id = ?", (brief_id,)).fetchone()[0] == 1

    poe.cmd_purge_agent_rows(apply=True, also=[brief_id])
    conn.execute("DELETE FROM ingest_watermark")
    conn.commit()
    poe.cmd_catchup()
    assert {m for (m,) in conn.execute("SELECT message FROM voice_signals")} == {CORRECTION}


@pytest.mark.skipif(not shutil.which("zstd"), reason="needs the zstd command")
def test_purge_reads_compressed_codex_rollouts(home):
    """Codex compresses old rollouts in place, which is where most of the proof is."""
    import subprocess
    path = write_codex(home, "00000000-0000-4000-8000-000000000003", "exec", BRIEF)
    subprocess.run(["zstd", "-q", "--rm", str(path)], check=True, stdin=subprocess.DEVNULL, timeout=30)
    assert not path.exists()
    conn = poe.db_connect()
    poe._upsert_signals(conn, [{
        "session_id": "00000000-0000-4000-8000-000000000003", "source_client": "codex",
        "timestamp": "2026-10-01T10:00:01.000Z", "signal": "correction", "label": "undo",
        "phrase": BRIEF, "message": BRIEF,
    }])
    assert len(poe.agent_written_rows(conn)) == 1
