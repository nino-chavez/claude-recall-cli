"""Local memory-note search behind `recall-cli.py find`. Every note here is made up."""

import importlib.util
import json
import sqlite3
import sys
from argparse import Namespace
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).with_name("recall-cli.py")
SPEC = importlib.util.spec_from_file_location("recall_cli", MODULE_PATH)
recall = importlib.util.module_from_spec(SPEC)
sys.modules["recall_cli"] = recall
SPEC.loader.exec_module(recall)


def write_note(root: Path, project: str, filename: str, body: str, **fields: str) -> Path:
    folder = root / project / "memory"
    folder.mkdir(parents=True, exist_ok=True)
    head = "".join(f"{key}: {value}\n" for key, value in fields.items())
    path = folder / filename
    path.write_text(f"---\n{head}---\n\n{body}\n" if fields else body, encoding="utf-8")
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_note(
        tmp_path, "-work-garden", "reference_greenhouse_vents.md",
        "The greenhouse vents open when the sensor battery is fresh.",
        name="greenhouse-vents", description='"Vents stay \\"shut\\" on a flat battery"',
    )
    write_note(
        tmp_path, "-work-bakery", "project_oven.md",
        "Print the oven schedule after the laptop wakes from sleep.",
        name="oven-schedule", description="How the bakery oven schedule is made",
    )
    return tmp_path


def names(found: dict) -> list[str]:
    return [note["name"] for note in found["results"]]


def test_finds_a_note_in_another_projects_folder_with_a_word_missing(root):
    found = recall.search_notes("greenhouse vents battery sensors thermostat", root)
    assert names(found) == ["greenhouse-vents"]
    assert found["query_words"] == 5 and found["words_required"] == 3
    note = found["results"][0]
    assert note["matched_words"] == 4
    assert note["description"] == 'Vents stay "shut" on a flat battery'
    assert note["path"].endswith("-work-garden/memory/reference_greenhouse_vents.md")


def test_counts_forms_of_one_word_once(root):
    # The oven note holds print, after, sleep and laptop: 4 of 7 words, but 5 of 8
    # if "prints" counts again.
    query = "printer print prints after sleep driver missing laptop"
    found = recall.search_notes(query, root)
    assert found["query_words"] == 7 and found["words_required"] == 5
    assert found["results"] == []


def test_uses_the_same_thresholds_as_the_cloud_search(root):
    words = "ant bee cow dog elk fox gnu hen ibis jay kiwi lynx".split()
    required = [
        recall.search_notes(" ".join(words[:count]), root)["words_required"]
        for count in range(1, 13)
    ]
    assert required == [1, 2, 2, 3, 3, 4, 5, 5, 6, 6, 7, 8]  # cloudflare/test/domain.test.ts


def test_skips_indexes_and_collapses_copies(root):
    text = (root / "-work-garden/memory/reference_greenhouse_vents.md").read_text()
    for project, filename in [
        ("-work-garden", "MEMORY.md"),
        ("-work-garden", "reference_garden_hub.md"),
    ]:
        write_note(root, project, filename, "greenhouse vents battery index")
    (root / "-work-garden-renamed" / "memory").mkdir(parents=True)
    (root / "-work-garden-renamed/memory/reference_greenhouse_vents.md").write_text(text)
    found = recall.search_notes("greenhouse vents battery", root)
    assert names(found) == ["greenhouse-vents"]
    assert found["searched"] == 2
    write_note(root, "-work-garden", "reference_hubcap_planter.md", "Hubcap planters need drainage.")
    assert names(recall.search_notes("hubcap drainage", root)) == ["reference_hubcap_planter"]


def test_handles_notes_without_frontmatter_and_queries_without_words(root):
    write_note(root, "-work-garden", "loose.md", "Compost bins need turning.")
    assert names(recall.search_notes("compost bins", root)) == ["loose"]
    assert recall.search_notes('" -- * _', root)["results"] == []
    assert recall.search_notes("compost", root / "missing")["searched"] == 0


def test_find_reports_notes_next_to_recipes_and_changes_no_note(root, tmp_path, monkeypatch, capsys):
    database = tmp_path / "recall.db"
    monkeypatch.setattr(recall, "DB_PATH", database)
    monkeypatch.setattr(recall, "NOTES_ROOT", root)
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.glob("*/memory/*")}

    recall.cmd_find(Namespace(query='greenhouse "vents" battery'))

    output = json.loads(capsys.readouterr().out)
    assert names(output["notes"]) == ["greenhouse-vents"]
    assert output["results"] == []
    assert before == {
        path: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.glob("*/memory/*")
    }
    # Note text stays out of the database that feeds the cloud outbox.
    with sqlite3.connect(database) as db:
        assert "greenhouse" not in "\n".join(db.iterdump())
