"""The work-state keys of a STATE.md project: on each note, in the index, in the filters and in open_projects."""

import json
import re
from fnmatch import fnmatchcase

import pytest
from test_index import FakeEmbedder, build, raw
from test_search import TopicEmbedder

from ragnarok import index
from ragnarok.index import IndexMismatch, connect, status, update
from ragnarok.metadata import resolve_file
from ragnarok.search import search
from ragnarok.tools import Tools

WORK_STATE = {
    # a STATE.md project: a note in its folder and a note in a subfolder
    "Work/Devops/cache-upgrade/STATE.md": (
        "---\nstatus: in-progress\nphase: deliver\ngoal: faster-api\nlabels: [infra, cache]\n"
        "waiting-on: the vendor quote\nnext: Run the load test on the staging queue.\nupdated: 2026-11-20\n---\n"
        "# Cache upgrade\n\nThe queue cache moves to a larger node.\n"
    ),
    "Work/Devops/cache-upgrade/research-sizing.md": "# Sizing\nThe queue cache needs twice the memory.\n",
    "Work/Devops/cache-upgrade/notes/bench/latency.md": "# Latency\nThe queue latency drops after the upgrade.\n",
    # a SUMMARY.md project (its folder is in the conftest vault)
    "Work/Devops/db-resize/SUMMARY.md": (
        "---\nstage: DESIGN\nstatus: active\nstate: paused\nupdated: 2026-10-01\n---\n"
        "# Resize\n\nResize the database servers.\n"
    ),
    "Home/Heating/SUMMARY.md": "---\nstate: done\n---\n# Heating\n",
    # a folder with both files: STATE.md wins
    "Home/Garden/SUMMARY.md": "---\nstate: in-progress\nupdated: 2026-09-01\n---\n# Garden\n",
    "Home/Garden/STATE.md": (
        "---\nstatus: paused\nphase: research\ngoal: home-comfort\nlabels: outdoor, water\nupdated: 2026-11-25\n---\n"
        "# Garden\n\nA drip line for the vegetable beds.\n"
    ),
    # a private STATE.md (Home/Budget/** is private)
    "Home/Budget/STATE.md": (
        "---\nstatus: in-progress\nphase: deliver\ngoal: faster-api\nlabels: [infra]\nupdated: 2026-11-30\n---\n"
        "# Budget\n\nThe queue budget for the cache.\n"
    ),
}

CACHE_KEYS = {
    "labels": ["infra", "cache"],
    "goal": "faster-api",
    "phase": "deliver",
    "waiting_on": "the vendor quote",
    "next": "Run the load test on the staging queue.",
    "updated": "2026-11-20",
}
EMPTY_KEYS = {"labels": [], "goal": None, "phase": None, "waiting_on": None, "next": None, "updated": None}
CACHE_NOTES = {
    "Work/Devops/cache-upgrade/STATE.md",
    "Work/Devops/cache-upgrade/research-sizing.md",
    "Work/Devops/cache-upgrade/notes/bench/latency.md",
}
GARDEN_NOTES = {"Home/Garden/STATE.md", "Home/Garden/SUMMARY.md"}
KEY_COLUMNS = ("labels", "goal", "phase", "waiting_on", "next", "updated")
KEY_SELECT = "SELECT labels, goal, phase, waiting_on, next, updated FROM notes WHERE path = ?"


def write(root, notes):
    for rel, text in notes.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def keys_of(meta):
    return {k: getattr(meta, k) for k in KEY_COLUMNS}


def row_keys(conn, path):
    row = conn.execute(KEY_SELECT, (path,)).fetchone()
    return {**dict(zip(KEY_COLUMNS, row, strict=True)), "labels": json.loads(row[0])}


@pytest.fixture
def cfg(vault):
    write(vault.root, WORK_STATE)
    vault.dimension = 8
    return vault


@pytest.fixture
def tools(vault):
    write(vault.root, WORK_STATE)
    vault.dimension = len(TopicEmbedder.TOPICS)
    conn = connect(vault)
    emb = TopicEmbedder()
    update(vault, conn, emb)
    return Tools(vault, conn, emb)


# --- metadata ----------------------------------------------------------------------------------------------------


def test_a_note_gets_the_keys_of_the_state_md_of_its_folder(cfg):
    assert keys_of(resolve_file(cfg, "Work/Devops/cache-upgrade/research-sizing.md")) == CACHE_KEYS
    assert keys_of(resolve_file(cfg, "Work/Devops/cache-upgrade/STATE.md")) == CACHE_KEYS
    garden = keys_of(resolve_file(cfg, "Home/Garden/SUMMARY.md"))
    assert garden == {**EMPTY_KEYS, "labels": ["outdoor", "water"], "goal": "home-comfort", "phase": "research",
                      "updated": "2026-11-25"}  # fmt: skip


def test_a_subfolder_note_gets_the_keys_of_the_nearest_state_md(cfg):
    note = "Work/Devops/cache-upgrade/notes/bench/latency.md"
    assert keys_of(resolve_file(cfg, note)) == CACHE_KEYS
    write(cfg.root, {"Work/Devops/cache-upgrade/notes/STATE.md": "---\ngoal: lower-latency\nlabels: [bench]\n---\n"})
    assert keys_of(resolve_file(cfg, note)) == {**EMPTY_KEYS, "goal": "lower-latency", "labels": ["bench"]}


def test_a_note_with_no_state_md_gets_empty_keys(cfg):
    assert keys_of(resolve_file(cfg, "Home/Astro/Theory/Field Stop.md")) == EMPTY_KEYS
    assert keys_of(resolve_file(cfg, "Work/Devops/db-resize/research-cpu.md")) == EMPTY_KEYS


def test_a_note_does_not_get_the_keys_of_a_private_state_md(cfg):
    cfg.private_patterns = [*cfg.private_patterns, "Work/Devops/cache-upgrade/STATE.md"]
    assert keys_of(resolve_file(cfg, "Work/Devops/cache-upgrade/research-sizing.md")) == EMPTY_KEYS
    assert keys_of(resolve_file(cfg, "Work/Devops/cache-upgrade/STATE.md")) == CACHE_KEYS


# --- index -------------------------------------------------------------------------------------------------------


def test_the_index_stores_the_keys(cfg):
    conn, _, _ = build(cfg)
    assert row_keys(conn, "Work/Devops/cache-upgrade/notes/bench/latency.md") == CACHE_KEYS
    assert row_keys(conn, "Home/Astro/Theory/Field Stop.md") == EMPTY_KEYS


def test_a_goal_change_reaches_the_notes_of_the_folder_at_the_next_update(cfg):
    conn, _, _ = build(cfg)
    state = cfg.root / "Work/Devops/cache-upgrade/STATE.md"
    state.write_text(state.read_text().replace("goal: faster-api", "goal: lower-cost"))
    emb = FakeEmbedder()
    result = update(cfg, conn, emb)
    assert (result.changed, result.rederived, emb.calls) == (1, 2, 0)
    for path in CACHE_NOTES:
        assert row_keys(conn, path) == {**CACHE_KEYS, "goal": "lower-cost"}


def test_a_state_md_change_reaches_the_notes_when_the_markers_leave_it_out(cfg):
    cfg.project_markers = ["SUMMARY.md"]
    conn, _, _ = build(cfg)
    state = cfg.root / "Work/Devops/cache-upgrade/STATE.md"
    state.write_text(state.read_text().replace("phase: deliver", "phase: qa"))
    update(cfg, conn, FakeEmbedder())
    assert row_keys(conn, "Work/Devops/cache-upgrade/notes/bench/latency.md") == {**CACHE_KEYS, "phase": "qa"}


def schema_3_index(cfg):
    """An index as a release with schema version 3 left it: no work-state columns."""
    conn, _, built = build(cfg)
    conn.close()
    conn = raw(cfg.index_path)
    have = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
    for column in KEY_COLUMNS:
        if column in have:
            conn.execute(f"ALTER TABLE notes DROP COLUMN {column}")
    conn.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    return built


def test_a_schema_3_index_gets_the_columns_and_rederives_the_notes_with_no_embedding(cfg):
    built = schema_3_index(cfg)
    conn = connect(cfg)
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == ("4",)
    columns = {r[1]: r[4] for r in conn.execute("PRAGMA table_info(notes)")}
    assert {k: columns[k] for k in KEY_COLUMNS} == {
        "labels": "'[]'",
        "goal": None,
        "phase": None,
        "waiting_on": None,
        "next": None,
        "updated": None,
    }
    assert row_keys(conn, "Work/Devops/cache-upgrade/research-sizing.md") == EMPTY_KEYS
    assert status(cfg, conn)["rules_hash"] is None
    emb = FakeEmbedder()
    result = update(cfg, conn, emb)
    # the notes below cache-upgrade, Garden and Budget get keys; the other notes are the same and are not written
    assert (result.added, result.changed, result.rederived, result.embedded, emb.calls) == (0, 0, 7, 0, 0)
    assert row_keys(conn, "Work/Devops/cache-upgrade/notes/bench/latency.md") == CACHE_KEYS
    assert status(cfg, conn)["notes"] == built.notes


def test_a_schema_3_index_of_another_dimension_is_refused(cfg):
    schema_3_index(cfg)
    cfg.dimension = 16
    with pytest.raises(IndexMismatch):
        connect(cfg)
    conn = raw(cfg.index_path)
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == ("3",)


def test_a_second_migration_from_schema_3_changes_nothing(cfg):
    schema_3_index(cfg)
    conn = connect(cfg)
    before = list(conn.execute("PRAGMA table_info(notes)"))
    index._migrate(cfg, conn, 3)
    assert list(conn.execute("PRAGMA table_info(notes)")) == before


# --- filters -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "filters", "expected"),
    [
        ("queue", {"goal": "faster-api"}, CACHE_NOTES),
        ("queue", {"phase": "deliver"}, CACHE_NOTES),
        ("queue", {"label": "infra"}, CACHE_NOTES),
        ("queue", {"label": "cache", "phase": "deliver"}, CACHE_NOTES),
        ("garden", {"label": "water"}, GARDEN_NOTES),
        ("garden", {"goal": "home-comfort", "phase": "research"}, GARDEN_NOTES),
        ("queue", {"label": "infr"}, set()),
        ("queue", {"goal": "faster-api", "phase": "research"}, set()),
    ],
)
def test_search_filters_by_goal_phase_and_label(tools, query, filters, expected):
    hits = search(tools.cfg, tools.conn, tools.embedder, query, limit=50, **filters)
    assert {h.path for h in hits} == expected
    assert {r["path"] for r in tools.search(query, limit=50, **filters)["results"]} == expected


@pytest.mark.parametrize(
    ("query", "filters", "expected"),
    [
        ("queue cache", {"goal": "faster-api"}, ["cache-upgrade"]),
        ("queue cache", {"phase": "deliver"}, ["cache-upgrade"]),
        ("queue cache", {"label": "infra"}, ["cache-upgrade"]),
        ("garden drip", {"label": "outdoor"}, ["Garden"]),
        ("garden drip", {"goal": "home-comfort"}, ["Garden"]),
        ("garden drip", {"phase": "research"}, ["Garden"]),
        ("queue cache", {"goal": "no-such-goal"}, []),
    ],
)
def test_find_projects_filters_by_goal_phase_and_label(tools, query, filters, expected):
    assert [p["project"] for p in tools.find_projects(query, **filters)["results"]] == expected


def test_a_deleted_state_md_clears_the_keys_of_its_notes_at_the_next_update(cfg):
    conn, _, _ = build(cfg)
    (cfg.root / "Work/Devops/cache-upgrade/STATE.md").unlink()
    update(cfg, conn, FakeEmbedder())
    for path in CACHE_NOTES - {"Work/Devops/cache-upgrade/STATE.md"}:
        assert row_keys(conn, path) == EMPTY_KEYS


# --- open_projects -----------------------------------------------------------------------------------------------


def grep_open_projects(cfg):
    """The open projects of the fixture by a plain read of the files: the status of each STATE.md, and the state of
    each SUMMARY.md in a folder with no STATE.md, without the private paths."""
    found = set()
    files = sorted(p for name in ("STATE.md", "SUMMARY.md") for p in cfg.root.rglob(name))
    state_dirs = {p.parent for p in files if p.name == "STATE.md"}
    for p in files:
        rel = p.relative_to(cfg.root).as_posix()
        if any(fnmatchcase(rel, pattern) for pattern in cfg.private_patterns):
            continue
        if p.name == "SUMMARY.md" and p.parent in state_dirs:
            continue
        key = "status" if p.name == "STATE.md" else "state"
        m = re.search(rf"^{key}: (.+)$", p.read_text(), re.MULTILINE)
        if m and m.group(1) in ("in-progress", "paused"):
            found.add((rel, m.group(1)))
    return found


def test_open_projects_equals_a_grep_of_the_fixture(tools):
    result = tools.open_projects()["results"]
    got = {(row["path"], row["status"]) for rows in result.values() for row in rows}
    assert got == grep_open_projects(tools.cfg)
    assert got == {
        ("Work/Devops/cache-upgrade/STATE.md", "in-progress"),
        ("Home/Garden/STATE.md", "paused"),
        ("Work/Devops/db-resize/SUMMARY.md", "paused"),
    }


def test_open_projects_gives_the_keys_of_state_md_and_sorts_by_updated(tools):
    result = tools.open_projects()
    assert result["count"] == 3
    assert [p["path"] for p in result["results"]["paused"]] == [
        "Home/Garden/STATE.md",
        "Work/Devops/db-resize/SUMMARY.md",
    ]
    (row,) = result["results"]["in-progress"]
    assert row == {
        "project": "cache-upgrade",
        "vault": "Work",
        "folder": "Work/Devops/cache-upgrade",
        "path": "Work/Devops/cache-upgrade/STATE.md",
        "status": "in-progress",
        "state": "in-progress",
        "stage": None,
        "gate": None,
        "description": "The queue cache moves to a larger node.",
        **CACHE_KEYS,
    }


def test_open_projects_filters_by_goal(tools):
    result = tools.open_projects(goal="faster-api")
    assert result["count"] == 1
    assert [p["path"] for p in result["results"]["in-progress"]] == ["Work/Devops/cache-upgrade/STATE.md"]
    assert [p["path"] for p in tools.open_projects(goal="home-comfort")["results"]["paused"]] == [
        "Home/Garden/STATE.md"
    ]
    assert tools.open_projects(goal="no-such-goal")["count"] == 0


def test_a_private_state_md_is_not_returned(tools):
    rows = [row for rows in tools.open_projects(states=["in-progress"])["results"].values() for row in rows]
    assert "Home/Budget/STATE.md" not in {row["path"] for row in rows}
    assert tools.find_projects("queue budget", label="infra")["results"][0]["project"] == "cache-upgrade"
    assert all(p["project"] != "Budget" for p in tools.find_projects("queue budget", label="infra")["results"])


def test_a_summary_md_with_a_note_status_keeps_the_state_of_the_project(tools):
    paused = tools.open_projects(states=["paused"])["results"]["paused"]
    assert "Work/Devops/db-resize/SUMMARY.md" in {p["path"] for p in paused}
    assert tools.open_projects(states=["active"])["count"] == 0


def test_a_summary_md_beside_a_private_state_md_is_not_returned(vault):
    write(vault.root, WORK_STATE)
    vault.private_patterns = [*vault.private_patterns, "Home/Garden/STATE.md"]
    vault.dimension = len(TopicEmbedder.TOPICS)
    conn = connect(vault)
    emb = TopicEmbedder()
    update(vault, conn, emb)
    paths = {p["path"] for rows in Tools(vault, conn, emb).open_projects()["results"].values() for p in rows}
    assert not paths & GARDEN_NOTES
