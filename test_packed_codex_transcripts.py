"""Codex packs a transcript into .jsonl.zst a week after its last write.

session-index.py and recall-cli.py have to find both forms and count a session
once. Every transcript here is made up.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
from argparse import Namespace
from pathlib import Path

import pytest

HERE = Path(__file__).parent
STAMP = 1_790_000_000_000_000_000


def load(filename: str):
    spec = importlib.util.spec_from_file_location(filename.removesuffix(".py").replace("-", "_") + "_packed", HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rollout_name(number: int) -> str:
    return f"rollout-2026-09-01T10-00-0{number}-00000000-0000-4000-8000-00000000000{number}.jsonl"


def write_rollout(folder: Path, number: int, *said: str) -> Path:
    """An invented Codex session: one meta line, then what was said."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "session_meta", "payload": {"id": f"session-{number}", "cwd": "/work/garden"}}]
    rows += [
        {"timestamp": "2026-09-01T10:00:00Z", "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}
        for text in said
    ]
    path = folder / rollout_name(number)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    os.utime(path, ns=(STAMP, STAMP))
    return path


def pack(path: Path, *, keep: bool = False) -> Path:
    """What Codex does: compress beside the original, keep its modification time, drop the original."""
    command = shutil.which("zstd")
    assert command, "these tests need the zstd command to make a packed fixture"
    packed = path.with_name(path.name + ".zst")
    subprocess.run([command, "-q", "-f", str(path), "-o", str(packed)],
                   check=True, stdin=subprocess.DEVNULL, timeout=30)
    stamp = path.stat().st_mtime_ns
    os.utime(packed, ns=(stamp, stamp))
    if not keep:
        path.unlink()
    return packed


@pytest.fixture
def index(tmp_path, monkeypatch):
    module = load("session-index.py")
    monkeypatch.setattr(module, "DB", str(tmp_path / "index.db"))
    monkeypatch.setattr(module, "HISTORY", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(module, "ARCHIVE_DIR", str(tmp_path / "cold"))
    monkeypatch.setattr(module, "TREES", {
        "claude": str(tmp_path / "claude"),
        "codex-archived": str(tmp_path / "archived_sessions"),
        "codex-sessions": str(tmp_path / "sessions"),
    })
    return module


def build(module, *, from_archives: bool = False) -> int:
    return module.cmd_build(Namespace(from_archives=from_archives))


def indexed(module) -> list[tuple[str, str]]:
    with sqlite3.connect(module.DB) as conn:
        return sorted(conn.execute("SELECT session_id, text FROM turns"))


def test_a_build_from_scratch_takes_in_packed_sessions(index, tmp_path):
    day = tmp_path / "sessions" / "2026" / "09" / "01"
    pack(write_rollout(day, 1, "where do the tomatoes go"))
    pack(write_rollout(tmp_path / "archived_sessions", 2, "when did we water the beans"))
    write_rollout(day, 3, "the plain one still counts")
    assert build(index) == 0
    assert indexed(index) == [
        ("session-1", "where do the tomatoes go"),
        ("session-2", "when did we water the beans"),
        ("session-3", "the plain one still counts"),
    ]


def test_the_zstd_command_is_used_where_python_has_no_module(index, tmp_path, monkeypatch):
    pack(write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go"))
    monkeypatch.setattr(index, "zstd_reader", lambda: shutil.which("zstd"))
    assert build(index) == 0
    assert indexed(index) == [("session-1", "where do the tomatoes go")]


def test_a_session_in_both_forms_counts_once_and_the_plain_file_wins(index, tmp_path):
    plain = write_rollout(tmp_path / "sessions", 1, "the first question asked")
    pack(plain, keep=True)
    write_rollout(tmp_path / "sessions", 1, "the first question asked", "and one more since it was resumed")
    assert build(index) == 0
    assert [text for _, text in indexed(index)] == ["and one more since it was resumed", "the first question asked"]


def test_packing_an_indexed_session_neither_rereads_nor_doubles_it(index, tmp_path, monkeypatch):
    plain = write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go")
    build(index)
    pack(plain)
    read = []
    monkeypatch.setattr(index, "transcript_lines", lambda path: read.append(path) or iter(()))
    assert build(index) == 0
    assert read == []
    assert indexed(index) == [("session-1", "where do the tomatoes go")]


def test_a_session_archived_after_indexing_is_not_counted_under_both_folders(index, tmp_path):
    plain = write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go")
    build(index)
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    pack(plain).rename(archive / (plain.name + ".zst"))
    build(index)
    assert indexed(index) == [("session-1", "where do the tomatoes go")]


def test_a_stub_left_in_sessions_does_not_replace_the_archived_text(index, tmp_path):
    """Codex has left a file holding only the meta line in sessions/ after archiving a thread (seen 2026-11-19)."""
    plain = write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go")
    build(index)
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    pack(plain).rename(archive / (plain.name + ".zst"))
    os.utime(write_rollout(tmp_path / "sessions", 1), ns=(STAMP + 10**9, STAMP + 10**9))
    for _ in range(2):  # and the next week's build leaves it alone
        assert build(index) == 0
        assert indexed(index) == [("session-1", "where do the tomatoes go")]


def test_a_stub_that_replaces_the_copy_in_use_brings_back_the_other_one(index, tmp_path):
    said = "where do the tomatoes go"
    write_rollout(tmp_path / "archived_sessions", 1, said)
    write_rollout(tmp_path / "sessions", 1, said)
    build(index)
    for number, folder in enumerate(("sessions", "archived_sessions"), 1):
        os.utime(write_rollout(tmp_path / folder, 1), ns=(STAMP + number * 10**9,) * 2)
        other = "archived_sessions" if folder == "sessions" else "sessions"
        write_rollout(tmp_path / other, 1, said)  # the modification time it had before
        for _ in range(2):
            build(index)
            assert indexed(index) == [("session-1", said)], folder


def test_a_session_archived_and_brought_back_is_read_again(index, tmp_path):
    said = "where do the tomatoes go"
    live = write_rollout(tmp_path / "sessions", 1, said)
    archived = tmp_path / "archived_sessions" / live.name
    archived.parent.mkdir()
    build(index)
    live.rename(archived)
    build(index)
    archived.rename(live)  # same modification time as the first build saw
    os.utime(write_rollout(tmp_path / "archived_sessions", 1), ns=(STAMP + 10**9, STAMP + 10**9))
    for _ in range(2):
        build(index)
        assert indexed(index) == [("session-1", said)]


def test_the_same_session_in_both_folders_counts_once(index, tmp_path):
    write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go", "and one more since")
    pack(write_rollout(tmp_path / "archived_sessions", 1, "where do the tomatoes go"))
    for _ in range(2):
        assert build(index) == 0
        assert [text for _, text in indexed(index)] == ["and one more since", "where do the tomatoes go"]


def test_rows_of_a_session_that_is_gone_for_good_are_kept(index, tmp_path):
    plain = write_rollout(tmp_path / "sessions", 1, "the only copy is in the index")
    build(index)
    plain.unlink()
    pack(write_rollout(tmp_path / "sessions", 2, "another session altogether"))
    build(index)
    assert ("session-1", "the only copy is in the index") in indexed(index)


@pytest.mark.parametrize("reader", ["module", "command"])
def test_a_broken_packed_file_is_reported_and_keeps_its_old_rows(index, tmp_path, monkeypatch, capsys, reader):
    if reader == "command":
        monkeypatch.setattr(index, "zstd_reader", lambda: shutil.which("zstd"))
    elif isinstance(index.zstd_reader(), str):
        pytest.skip("this Python has no compression.zstd")
    plain = write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go")
    build(index)
    packed = pack(plain)
    packed.write_bytes(packed.read_bytes()[:-6])  # a new modification time too, so the build looks again
    pack(write_rollout(tmp_path / "sessions", 2, "the next file is still indexed"))
    assert build(index) == 1
    assert "NOT INDEXED: 1 packed" in capsys.readouterr().out
    assert indexed(index) == [("session-1", "where do the tomatoes go"), ("session-2", "the next file is still indexed")]


def test_with_no_zstd_at_all_the_build_says_how_many_it_missed(index, tmp_path, monkeypatch, capsys):
    pack(write_rollout(tmp_path / "sessions", 1, "where do the tomatoes go"))
    pack(write_rollout(tmp_path / "sessions", 2, "when did we water the beans"))
    monkeypatch.setattr(index, "zstd_reader", lambda: None)
    assert build(index) == 1
    assert "NOT INDEXED: 2 packed Codex transcript(s) (no zstd" in capsys.readouterr().out
    monkeypatch.undo()


def test_packed_members_of_a_cold_archive_are_indexed_once(index, tmp_path):
    source = tmp_path / "home" / ".codex" / "sessions"
    both = write_rollout(source, 1, "in the archive in both forms")
    pack(both, keep=True)
    pack(write_rollout(source, 2, "in the archive packed only"))
    cold = tmp_path / "cold" / "codex-sessions"
    cold.mkdir(parents=True)
    tar_path = tmp_path / "2026-09.tar"
    with tarfile.open(tar_path, "w") as tar:
        for path in sorted(source.iterdir()):
            tar.add(path, arcname=str(path.relative_to(tmp_path / "home")))
    subprocess.run([shutil.which("zstd"), "-q", str(tar_path), "-o", str(cold / "2026-09.tar.zst")],
                   check=True, stdin=subprocess.DEVNULL, timeout=30)
    expected = [("session-1", "in the archive in both forms"), ("session-2", "in the archive packed only")]
    assert build(index, from_archives=True) == 0
    assert indexed(index) == expected
    assert build(index, from_archives=True) == 0
    assert indexed(index) == expected


@pytest.fixture
def recall(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return load("recall-cli.py")


def test_recall_finds_a_packed_codex_session_by_id(recall, tmp_path):
    packed = pack(write_rollout(tmp_path / ".codex" / "sessions" / "2026" / "09" / "01", 1, "where do the tomatoes go"))
    archived = pack(write_rollout(tmp_path / ".codex" / "archived_sessions", 2, "when did we water the beans"))
    assert recall._find_session_file("00000000-0000-4000-8000-000000000001", source_client="codex") == packed
    assert recall._find_session_file("00000000-0000-4000-8000-000000000002", source_client="codex") == archived
    assert recall._find_session_file("00000000-0000-4000-8000-000000000009", source_client="codex") is None


def test_recall_prefers_the_plain_file_even_when_the_packed_one_is_newer(recall, tmp_path):
    plain = write_rollout(tmp_path / ".codex" / "sessions", 1, "where do the tomatoes go")
    packed = pack(plain, keep=True)
    os.utime(packed, ns=(STAMP + 10**9, STAMP + 10**9))
    assert recall._find_session_file("00000000-0000-4000-8000-000000000001", source_client="codex") == plain
