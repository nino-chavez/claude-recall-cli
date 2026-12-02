"""Regression tests for Claude, Codex, and Gemini transcript normalization."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parent / "poe-extract.py"
spec = importlib.util.spec_from_file_location("poe_extract_cross_client", SCRIPT)
poe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poe)


def _write_jsonl(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def test_project_labels_are_portable_across_machine_homes():
    assert (
        poe._cwd_to_label(
            "/Users/nino.chavez/Workspace/dev/tools/claude-recall-cli"
        )
        == "tools/claude-recall-cli"
    )
    assert (
        poe._cwd_to_label("/home/runner/Workspace/dev/apps/example")
        == "apps/example"
    )
    assert poe._cwd_to_label("/Users/nino.chavez/Documents/notes") == "Documents/notes"


def test_project_label_fallbacks_do_not_encode_machine_home(tmp_path):
    encoded_dir = tmp_path / "-Users-nino-chavez-Workspace-dev-wip-example"
    encoded_dir.mkdir()
    claude_transcript = _write_jsonl(
        encoded_dir / "session.jsonl",
        [{"type": "user", "message": {"content": "No cwd in this fixture."}}],
    )
    assert poe.project_label_for(claude_transcript) == "wip-example"

    project_hash = "a" * 64
    chats_dir = tmp_path / project_hash / "chats"
    chats_dir.mkdir(parents=True)
    gemini_transcript = chats_dir / "session.json"
    gemini_transcript.write_text(
        json.dumps({"sessionId": "g1", "messages": []})
    )
    assert poe.project_label_for(gemini_transcript) == f"gemini/{project_hash[:12]}"


def test_codex_uses_event_messages_and_ignores_injected_user_context(tmp_path):
    session_id = "019fc4a9-f447-70e2-9ab6-746e66cfe97f"
    transcript = _write_jsonl(
        tmp_path / f"rollout-2026-08-02T17-48-20-{session_id}.jsonl",
        [
            {
                "type": "session_meta",
                "timestamp": "2026-08-02T17:48:20Z",
                "payload": {
                    "id": session_id,
                    "cwd": "/Users/nino/Workspace/dev/tools/claude-recall-cli",
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-08-02T17:48:21Z",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "<environment_context>machine supplied</environment_context>",
                        }
                    ],
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-08-02T17:48:22Z",
                "payload": {
                    "type": "user_message",
                    "message": "I prefer editing the existing parser because duplicate miners drift.",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-08-02T17:48:23Z",
                "payload": {
                    "type": "agent_message",
                    "phase": "commentary",
                    "message": "I am checking the current parser before changing it.",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-08-02T17:48:24Z",
                "payload": {
                    "type": "agent_message",
                    "phase": "final_answer",
                    "message": (
                        "The parser now normalizes both transcript formats while preserving "
                        "source provenance and excluding injected context from user evidence."
                    ),
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-08-02T17:48:25Z",
                "payload": {"type": "user_message", "message": "go"},
            },
        ],
    )

    assert poe.transcript_source(transcript) == "codex"
    assert poe.session_id_for(transcript) == session_id
    assert poe.project_label_for(transcript) == "tools/claude-recall-cli"

    messages = list(poe.iter_user_messages(transcript))
    assert [message for _ts, message, _prior in messages] == [
        "I prefer editing the existing parser because duplicate miners drift.",
        "go",
    ]
    assert "environment_context" not in " ".join(message for _ts, message, _ in messages)

    pairs = list(poe.iter_pairs(transcript))
    assert len(pairs) == 1
    assert pairs[0][1] == "go"
    assert "normalizes both transcript formats" in pairs[0][0]

    signals = poe._extract_from_file(transcript)
    assert signals
    assert {record["source_client"] for record in signals} == {"codex"}
    assert {record["session_id"] for record in signals} == {session_id}

    validated = poe._extract_validated_from_file(transcript)
    assert len(validated) == 1
    assert validated[0]["source_client"] == "codex"


def test_claude_transcript_behavior_is_preserved(tmp_path):
    transcript = _write_jsonl(
        tmp_path / "claude-session.jsonl",
        [
            {
                "type": "assistant",
                "timestamp": "2026-08-01T10:00:00Z",
                "cwd": "/Users/nino/Workspace/dev/apps/example",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "The implementation is complete and verified against the "
                                "repository tests, with the remaining human gate documented."
                            ),
                        }
                    ]
                },
            },
            {
                "type": "user",
                "timestamp": "2026-08-01T10:01:00Z",
                "message": {"content": "go"},
            },
        ],
    )

    assert poe.transcript_source(transcript) == "claude"
    assert poe.project_label_for(transcript) == "apps/example"
    assert len(list(poe.iter_pairs(transcript))) == 1
    signals = poe._extract_from_file(transcript)
    assert len(signals) == 1
    assert signals[0]["source_client"] == "claude"


def test_gemini_json_transcript_is_normalized(tmp_path):
    session_id = "a3b47b2c-7dde-41bf-b101-8c67262cad62"
    project_dir = tmp_path / "project-hash"
    chats_dir = project_dir / "chats"
    chats_dir.mkdir(parents=True)
    (project_dir / ".project_root").write_text(
        "/Users/nino/Workspace/dev/apps/gemini-example\n"
    )
    transcript = chats_dir / "session-2026-08-02T20-00-a3b47b2c.json"
    transcript.write_text(
        json.dumps(
            {
                "sessionId": session_id,
                "projectHash": "project-hash",
                "messages": [
                    {
                        "id": "u1",
                        "timestamp": "2026-08-02T20:00:00Z",
                        "type": "user",
                        "content": "I prefer one shared instruction source across every harness.",
                    },
                    {
                        "id": "g1",
                        "timestamp": "2026-08-02T20:00:01Z",
                        "type": "gemini",
                        "content": (
                            "The shared source is wired through a thin Gemini adapter and "
                            "the transcript remains local until redacted records are staged."
                        ),
                    },
                    {
                        "id": "u2",
                        "timestamp": "2026-08-02T20:00:02Z",
                        "type": "user",
                        "content": "go",
                    },
                ],
            }
        )
    )

    assert poe.transcript_source(transcript) == "gemini"
    assert poe.session_id_for(transcript) == session_id
    assert poe.project_label_for(transcript) == "apps/gemini-example"
    pairs = list(poe.iter_pairs(transcript))
    assert len(pairs) == 1
    assert "shared source is wired" in pairs[0][0]
    signals = poe._extract_from_file(transcript)
    assert signals
    assert {record["source_client"] for record in signals} == {"gemini"}


def test_codex_queue_entry_resolves_after_archive_move(tmp_path):
    session_id = "019fc4a9-f447-70e2-9ab6-746e66cfe97f"
    sessions = tmp_path / "sessions"
    archived = tmp_path / "archived_sessions"
    sessions.mkdir()
    archived.mkdir()
    moved = archived / f"rollout-2026-08-02T17-48-20-{session_id}.jsonl"
    moved.write_text("{}\n")

    old_sessions = poe.CODEX_SESSIONS_DIR
    old_archived = poe.CODEX_ARCHIVED_SESSIONS_DIR
    poe.CODEX_SESSIONS_DIR = sessions
    poe.CODEX_ARCHIVED_SESSIONS_DIR = archived
    try:
        resolved = poe._resolve_queued_transcript(
            {
                "source_client": "codex",
                "session_id": session_id,
                "transcript_path": str(sessions / "missing.jsonl"),
            }
        )
    finally:
        poe.CODEX_SESSIONS_DIR = old_sessions
        poe.CODEX_ARCHIVED_SESSIONS_DIR = old_archived

    assert resolved == moved


def _retention_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE ingest_watermark (
            session_path TEXT PRIMARY KEY,
            source_client TEXT NOT NULL,
            last_mtime_ns INTEGER NOT NULL,
            last_ingested TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    return conn


def test_retention_report_only_covers_unchanged_archived_files_after_grace(tmp_path):
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    now = datetime(2026, 8, 3, 12, 0, tzinfo=timezone.utc)

    covered = archive / "covered.jsonl"
    changed = archive / "changed.jsonl"
    recent = archive / "recent.jsonl"
    uncovered = archive / "uncovered.jsonl"
    for path in (covered, changed, recent, uncovered):
        path.write_text("{}\n")

    old_ns = int((now - timedelta(days=10)).timestamp() * 1_000_000_000)
    recent_ns = int((now - timedelta(days=1)).timestamp() * 1_000_000_000)
    os.utime(covered, ns=(old_ns, old_ns))
    os.utime(changed, ns=(old_ns, old_ns))
    os.utime(uncovered, ns=(old_ns, old_ns))
    os.utime(recent, ns=(recent_ns, recent_ns))

    conn = _retention_conn()
    conn.execute(
        "INSERT INTO ingest_watermark VALUES (?, 'codex', ?, datetime('now'))",
        (str(covered), covered.stat().st_mtime_ns),
    )
    conn.execute(
        "INSERT INTO ingest_watermark VALUES (?, 'codex', ?, datetime('now'))",
        (str(changed), changed.stat().st_mtime_ns - 1),
    )
    conn.execute(
        "INSERT INTO ingest_watermark VALUES (?, 'codex', ?, datetime('now'))",
        (str(recent), recent.stat().st_mtime_ns),
    )

    report = poe.build_retention_report(
        conn, archive, grace_days=7, now=now, list_covered=True
    )

    assert report["scanned_files"] == 4
    assert report["watermark_covered"]["files"] == 1
    assert report["changed_after_ingest"]["files"] == 1
    assert report["too_recent"]["files"] == 1
    assert report["uncovered"]["files"] == 1
    assert report["errors"]["files"] == 0
    assert report["deletion_authorized"] is False
    assert [item["path"] for item in report["covered_files"]] == [str(covered)]


def test_retention_report_returns_zero_for_missing_archive_and_rejects_bad_grace(tmp_path):
    conn = _retention_conn()

    report = poe.build_retention_report(conn, tmp_path / "missing")
    assert report["archive_exists"] is False
    assert report["scanned_files"] == 0
    assert report["deletion_authorized"] is False

    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    try:
        poe.build_retention_report(conn, archive, grace_days=-1)
        assert False, "negative grace should fail"
    except ValueError:
        pass


def test_assemble_creates_missing_output_directory(tmp_path):
    old_db = poe.RECALL_DB
    old_poe_dir = poe.POE_DIR
    old_stack = poe.STACK_PATH
    old_corpus = poe.CORPUS_PATH
    poe.RECALL_DB = tmp_path / "recall.db"
    poe.POE_DIR = tmp_path / "poe"
    poe.STACK_PATH = poe.POE_DIR / "stack.md"
    poe.CORPUS_PATH = poe.POE_DIR / "corpus.jsonl"
    try:
        conn = poe.db_connect()
        conn.execute(
            """
            INSERT INTO voice_signals
                (session_id, source_client, project, timestamp, signal_type,
                 label, phrase, message, prior_assistant, phrase_hash)
            VALUES (?, 'codex', 'tools/recall', '2026-08-03T12:00:00Z',
                    'preference', 'prefer', ?, ?, '', ?)
            """,
            ("s1", "Prefer portable paths across machines.",
             "Prefer portable paths across machines.", "hash-1"),
        )
        conn.commit()
        conn.close()

        poe.cmd_assemble(_skip_catchup=True)
        assert poe.STACK_PATH.exists()
    finally:
        poe.RECALL_DB = old_db
        poe.POE_DIR = old_poe_dir
        poe.STACK_PATH = old_stack
        poe.CORPUS_PATH = old_corpus


# --- Codex rollouts as written since September 2026 --------------------------
#
# Turns are `item_completed` events, and a rollout is compressed about a week
# after its last write. All of the text below is invented.

SESSION = "019fc4a9-f447-70e2-9ab6-746e66cfe97f"
TYPED = "don't repaint the north shed, the old primer is still wet"
ANSWER = (
    "The shed is primed and the first coat is on the south wall. "
    "The north wall still needs sanding before it can take paint."
)
APP_CLIENT = "3d0c7f52-6f5e-4c1b-9a43-0c9f2c6f8a11"       # UUIDv4
CLI_CLIENT = "01a1e268-c3db-7be1-ab03-24106b754443"       # UUIDv7


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Redirect every path catch-up touches into a temp home."""
    claude, codex = tmp_path / ".claude", tmp_path / ".codex"
    monkeypatch.setattr(poe, "PROJECTS_DIR", claude / "projects")
    monkeypatch.setattr(poe, "CODEX_SESSIONS_DIR", codex / "sessions")
    monkeypatch.setattr(poe, "CODEX_ARCHIVED_SESSIONS_DIR", codex / "archived_sessions")
    monkeypatch.setattr(poe, "GEMINI_SESSIONS_DIR", tmp_path / ".gemini" / "tmp")
    monkeypatch.setattr(poe, "POE_DIR", claude / "poe")
    monkeypatch.setattr(poe, "STACK_PATH", claude / "poe" / "stack.md")
    monkeypatch.setattr(poe, "CORPUS_PATH", claude / "poe" / "corpus.jsonl")
    monkeypatch.setattr(poe, "RECALL_DB", claude / "recall.db")
    monkeypatch.setattr(poe, "_CODEX_SUBAGENT_CACHE", {})
    (codex / "archived_sessions").mkdir(parents=True)
    return tmp_path


def started(trigger: str | None = "composer") -> dict:
    payload = {"type": "task_started"}
    if trigger:
        payload["turn_attribution"] = {"turn_trigger": trigger}
    return payload


def said(text: str, client_id: str | None = APP_CLIENT) -> dict:
    item = {"type": "UserMessage", "content": [{"type": "text", "text": text, "text_elements": []}]}
    if client_id:
        item["client_id"] = client_id
    return {"type": "item_completed", "item": item}


def agent(text: str, phase: str = "final_answer", options: list[str] | None = None) -> dict:
    item = {"type": "AgentMessage", "phase": phase, "content": [{"type": "Text", "text": text}]}
    if options is not None:
        item.update(delivery="async", questions=[{"title": text, "options": options or None}])
    return {"type": "item_completed", "item": item}


def card_reply(*answers: tuple[str, str]) -> str:
    body = json.dumps([{"questionItemId": "[]", "question": q, "answer": a} for q, a in answers])
    return f"<send_user_message_question_reply>\n{body}\n</send_user_message_question_reply>\n"


def new_rollout(home: Path, *events: dict, source="vscode", session: str = SESSION) -> Path:
    folder = home / ".codex" / "sessions" / "2026" / "10" / "01"
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "session_meta", "timestamp": "2026-10-01T10:00:00.000Z",
             "payload": {"id": session, "source": source, "cwd": "/tmp/greenhouse"}}]
    for i, payload in enumerate(events):
        rows.append({"type": "event_msg", "timestamp": f"2026-10-01T10:{i:02d}:01.000Z", "payload": payload})
    return _write_jsonl(folder / f"rollout-2026-10-01T10-00-00-{session}.jsonl", rows)


def compress(path: Path) -> Path:
    """Compress in place the way Codex does: the new file keeps the old mtime."""
    subprocess.run(["zstd", "-q", "--rm", str(path)], check=True, stdin=subprocess.DEVNULL, timeout=30)
    assert not path.exists()
    return path.with_name(path.name + ".zst")


def turns(path: Path) -> list[str]:
    return [text for _ts, text, _prior in poe.iter_user_messages(path)]


def stored_rows(sql: str = "SELECT session_id, project, phrase FROM voice_signals ORDER BY id") -> list[tuple]:
    conn = sqlite3.connect(poe.RECALL_DB)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_codex_item_format_gives_typed_turns_and_final_answers(home):
    path = new_rollout(
        home, started(),
        agent("Looking at the shed now.", phase="commentary"), agent(ANSWER),
        started(), said(TYPED + "\n"),
        {"type": "item_completed", "item": {
            "type": "CommandExecution", "aggregated_output": '"UserMessage" revert the shed'}},
        {"type": "item_completed", "item": {
            "type": "HookPrompt", "content": [{"type": "text", "text": "Do not revert the shed."}]}},
    )
    assert [(text, prior) for _ts, text, prior in poe.iter_user_messages(path)] == [(TYPED, ANSWER)]
    assert [(a, u) for a, u, _ts in poe.iter_pairs(path)] == [(ANSWER, TYPED)]


def test_codex_commentary_is_not_paired_as_a_final_answer(home):
    path = new_rollout(home, started(), agent(ANSWER, phase="commentary"), said("go\n"))
    assert list(poe.iter_pairs(path)) == []


@pytest.mark.parametrize("sections", [
    '\n<in-app-browser-context source="ambient-ui-state">\nNot part of the request.\n'
    "# In app browser:\n- Current URL: http://localhost:4000/revert-instead\n</in-app-browser-context>\n",
    "\n# Files mentioned by the user:\n\n## shed.jpg: /tmp/shed.jpg\nImage attachment: true\n",
    '\n# Files pasted by the user:\n\n## "# Undo the paint plan ## Do this instead…": /tmp/Pasted text.txt\n',
    "# Context from my IDE setup:\n\n## Open tabs:\n- revert.py: src/revert.py\n",
    "# Files mentioned by the user:\n\n## a.jpg: /tmp/a.jpg\n\n"
    '<in-app-browser-context source="x">\n# In app browser:\n- one tab\n</in-app-browser-context>\n',
], ids=["browser", "files", "pasted", "ide", "files-and-browser"])
@pytest.mark.parametrize("heading", ["## My request:", "## My request for Codex:"])
def test_codex_app_sections_are_cut_from_a_typed_turn(home, sections, heading):
    path = new_rollout(home, started(), said(f"{sections}\n{heading}\n{TYPED}\n"))
    assert turns(path) == [TYPED]


def test_codex_app_sections_with_no_request_are_not_a_turn(home):
    files = "# Files mentioned by the user:\n\n## revert.jpg: /tmp/revert.jpg\n"
    browser = '<in-app-browser-context source="x">\nrevert it\n</in-app-browser-context>\n'
    assert turns(new_rollout(home, started(), said(files), said(browser))) == []


def test_typed_text_that_quotes_the_request_heading_is_kept_whole(home):
    text = "why did you print this line?\n## My request:\nin the summary"
    assert turns(new_rollout(home, started(), said(text))) == [text]


def test_codex_card_answer_is_his_only_when_he_wrote_it(home):
    """Picking an offered option sends the agent's own words back."""
    question = "Which wall should I paint first?"
    path = new_rollout(
        home, started(), agent(question, options=["Undo the north wall instead", "South wall"]), agent(ANSWER),
        started("send_user_message_async_question"),
        said(card_reply((question, "Undo the north wall instead"), ("And the roof?", "no, leave the roof alone until spring"))),
    )
    assert [(text, prior) for _ts, text, prior in poe.iter_user_messages(path)] == [
        ("no, leave the roof alone until spring", "And the roof?")]


def test_codex_card_answer_does_not_approve_the_last_final_answer(home):
    """It replies to the card. Pairing it would file ANSWER as a validated response."""
    question = "Is the gate unlocked yet, so the paint can be delivered on Tuesday?"
    path = new_rollout(
        home, started(), agent(question, options=[]), agent(ANSWER),
        started("send_user_message_async_question"), said(card_reply((question, "unlocked"))),
        agent(ANSWER + " Delivered."), started(), said("go\n"),
    )
    assert turns(path) == ["unlocked", "go"]
    assert [(a, u) for a, u, _ts in poe.iter_pairs(path)] == [(ANSWER + " Delivered.", "go")]


def test_codex_question_card_is_not_a_response_shape(home):
    """A card he answers in the composer instead is still a question, not a reply he accepted."""
    question = "Should the new hinges go on the north door or the south door first?"
    path = new_rollout(home, started(), agent(question, options=["North", "South"]), started(), said("go\n"))
    assert [prior for _ts, _text, prior in poe.iter_user_messages(path)] == [question]
    assert list(poe.iter_pairs(path)) == []


def test_codex_reply_after_a_card_does_not_approve_the_answer_before_it(home):
    """A card that follows a final answer is what the next message replies to."""
    question = "Should I paint the gate next?"
    path = new_rollout(
        home, started(), said("how far along is the shed?\n"), agent(ANSWER),
        agent(question, options=["Yes", "Not yet"]), started(), said("go\n"),
    )
    assert turns(path) == ["how far along is the shed?", "go"]
    assert list(poe.iter_pairs(path)) == []


def test_codex_card_answer_is_checked_against_its_own_card(home):
    """Wording that an earlier card offered is his own when this card did not offer it."""
    first, second = "Which wall should I paint first?", "What should the gate sign say?"
    path = new_rollout(
        home, started(), agent(first, options=["North wall", "South wall"]),
        started("send_user_message_async_question"), said(card_reply((first, "South wall"))),
        agent(second, options=["Closed", "Open"]),
        started("send_user_message_async_question"), said(card_reply((second, "North wall"))),
        agent("Which brush?", options=["Wide", "Narrow"]),
        started("send_user_message_async_question"), said(card_reply(("A card this file lacks", "Wide"))),
    )
    assert [(text, prior) for _ts, text, prior in poe.iter_user_messages(path)] == [("North wall", second)]


def test_codex_turn_that_a_program_opened_is_skipped(home):
    """The wording is ordinary, so only how the turn started can reject it."""
    brief = "Do not repaint the shed. Revert the primer instead, because it is wet."
    for trigger, client in [("queue", CLI_CLIENT), ("automation_cron_scheduled", APP_CLIENT),
                            ("automation_heartbeat_scheduled", None)]:
        path = new_rollout(home, started(trigger), said(brief, client), said(TYPED))
        assert turns(path) == [TYPED], trigger


@pytest.mark.parametrize("trigger, client", [
    ("queue", APP_CLIENT.upper()),   # sent from the phone while the agent was busy
    ("queue", None),
    ("remote_ios", CLI_CLIENT),
    ("composer", APP_CLIENT),
    ("some_future_trigger", CLI_CLIENT),
    (None, APP_CLIENT),              # older Codex: the turn does not say
])
def test_codex_turn_he_opened_is_kept(home, trigger, client):
    assert turns(new_rollout(home, started(trigger), said(TYPED, client))) == [TYPED]


def test_odd_records_do_not_stop_the_reader(home):
    path = new_rollout(
        home,
        {"type": "task_started", "turn_attribution": "composer"},
        {"type": "item_completed", "item": ["UserMessage"]},
        {"type": "item_completed", "item": {"type": "UserMessage", "client_id": 7, "content": "revert it"}},
        {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "x"}],
                                            "questions": ["Which?", {"options": [1]}]}},
        said('<send_user_message_question_reply>\n["no", {"answer": null}]\n</send_user_message_question_reply>'),
        said("<send_user_message_question_reply>\n[broken]\n</send_user_message_question_reply>"),
        said(TYPED),
    )
    assert turns(path) == [TYPED]


@pytest.mark.parametrize("text", [
    "<heartbeat>\n  <automation_id>shed-check</automation_id>\n  <instructions>\nDo not revert it.\n  </instructions>\n</heartbeat>\n",
    "<realtime_delegation>\n  <input>revert the shed instead</input>\n</realtime_delegation>",
    "Automation: Shed check\nAutomation ID: shed-check\n\nDo not revert the primer.",
    "<codex_delegation>\n <input>Do not revert the primer.</input>\n</codex_delegation>",
])
def test_codex_envelopes_are_dropped_by_wording_when_the_turn_does_not_say(home, text):
    assert turns(new_rollout(home, started(None), said(text), said(TYPED))) == [TYPED]


@pytest.mark.parametrize("source", ["exec", {"subagent": {"other": "guardian"}}])
def test_codex_agent_runs_stay_out_in_the_item_format(home, source):
    path = new_rollout(home, started(), said(TYPED), source=source)
    assert turns(path) == []
    compress(path)
    poe.cmd_catchup(include_codex=True)
    assert stored_rows() == []


def test_catchup_reads_compressed_rollouts_in_both_folders(home):
    other = "019fc4a9-f447-70e2-9ab6-746e66cfe980"
    compress(new_rollout(home, agent(ANSWER), started(), said(TYPED)))
    archived = compress(new_rollout(home, started(), said("revert the greenhouse door to the old hinge"), session=other))
    shutil.move(archived, poe.CODEX_ARCHIVED_SESSIONS_DIR / archived.name)
    poe.cmd_catchup(include_codex=True)
    rows = stored_rows()
    assert {row[0] for row in rows} == {SESSION, other}
    assert {row[1] for row in rows} == {"/tmp/greenhouse"}
    assert TYPED in {row[2] for row in rows}


@pytest.mark.parametrize("touched", [False, True], ids=["same-mtime", "new-mtime"])
def test_rollout_compressed_after_it_was_read_is_not_stored_twice(home, monkeypatch, touched):
    path = new_rollout(home, agent(ANSWER), started(), said(TYPED), agent(ANSWER + " Done."), said("go"))
    poe.cmd_catchup(include_codex=True)
    replies = "SELECT response_text FROM validated_responses"
    before, replies_before = stored_rows(), stored_rows(replies)
    assert before and replies_before
    packed = compress(path)
    if touched:
        os.utime(packed, ns=(packed.stat().st_mtime_ns + 10**9,) * 2)
    opened = []
    read_lines = poe._read_lines
    monkeypatch.setattr(poe, "_read_lines", lambda p: opened.append(p) or read_lines(p))
    poe.cmd_catchup(include_codex=True)
    assert bool(opened) is touched, "an unchanged rollout costs a stat, compressed or not"
    assert (stored_rows(), stored_rows(replies)) == (before, replies_before)


def test_rollouts_marked_read_by_the_old_reader_are_read_once_more(home):
    """It advanced the watermark of every new-format rollout and stored nothing."""
    path = new_rollout(home, started(), said(TYPED))
    conn = poe.db_connect()
    conn.execute("DELETE FROM ingest_meta")
    poe._watermark_set(conn, str(path), path.stat().st_mtime_ns, "codex")
    poe._watermark_set(conn, "/tmp/claude.jsonl", 7, "claude")
    conn.commit()
    conn.close()
    poe.cmd_catchup(include_codex=True)
    assert stored_rows()
    conn = poe.db_connect()
    assert poe._watermark_get(conn, str(path)) == path.stat().st_mtime_ns, "only once"
    assert poe._watermark_get(conn, "/tmp/claude.jsonl") == 7
    conn.close()


def test_zstd_is_found_outside_path_and_its_absence_marks_nothing_read(home, monkeypatch, capsys):
    """launchd gives the scheduled worker a PATH without Homebrew."""
    tools = home / "tools"
    tools.mkdir()
    (tools / "zstd").symlink_to(shutil.which("zstd"))
    compress(new_rollout(home, started(), said(TYPED)))
    monkeypatch.setenv("PATH", str(home / "empty"))
    monkeypatch.setattr(poe, "ZSTD_FALLBACK_PATH", str(home / "empty"))
    poe.cmd_catchup(include_codex=True)
    assert stored_rows() == []
    assert "zstd" in capsys.readouterr().err
    monkeypatch.setattr(poe, "ZSTD_FALLBACK_PATH", str(tools))
    poe.cmd_catchup(include_codex=True)
    assert stored_rows()


def test_damaged_compressed_rollout_is_retried_and_does_not_stop_the_sweep(home, capsys):
    other = "019fc4a9-f447-70e2-9ab6-746e66cfe980"
    filler = [{"type": "token_count", "info": os.urandom(400).hex()} for _ in range(50)]
    packed = compress(new_rollout(home, started(), said(TYPED), *filler))
    whole, mtime = packed.read_bytes(), packed.stat().st_mtime_ns
    packed.write_bytes(whole[: len(whole) // 2])
    os.utime(packed, ns=(mtime, mtime))
    new_rollout(home, started(), said("revert the greenhouse door to the old hinge"), session=other)
    poe.cmd_catchup(include_codex=True)
    assert {row[0] for row in stored_rows()} == {other}
    assert packed.name in capsys.readouterr().err
    packed.write_bytes(whole)
    os.utime(packed, ns=(mtime, mtime))
    poe.cmd_catchup(include_codex=True)
    assert {row[0] for row in stored_rows()} == {SESSION, other}


def test_queued_codex_session_resolves_to_its_compressed_rollout(home):
    path = new_rollout(home, started(), said(TYPED))
    entry = {"source_client": "codex", "session_id": SESSION, "transcript_path": str(path)}
    packed = compress(path)
    assert poe._resolve_queued_transcript(entry) == packed


def test_retention_report_counts_compressed_rollouts_under_their_plain_name(home):
    packed = compress(new_rollout(home, started(), said(TYPED)))
    moved = Path(shutil.move(packed, poe.CODEX_ARCHIVED_SESSIONS_DIR / packed.name))
    poe.cmd_catchup(include_codex=True)
    conn = poe.db_connect()
    report = poe.build_retention_report(conn, poe.CODEX_ARCHIVED_SESSIONS_DIR, grace_days=0, list_covered=True)
    conn.close()
    assert [item["path"] for item in report["covered_files"]] == [str(moved)]
