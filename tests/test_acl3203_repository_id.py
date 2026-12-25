"""ACL-3203: the tracker config names the repository by its numeric GitHub id.

The rename-aware tracker engine matches live GitHub objects by this id, so the
checks keep working while the repository moves to another owner. The id must
be in the config before the move; the flip (ACL-3192) changed the name and
added ``previous_repositories``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "tracker/config.json"


def _project():
    return json.loads(CONFIG.read_text(encoding="utf-8"))["project"]


def test_config_carries_a_positive_integer_repository_id():
    project = _project()
    assert "repository_id" in project
    value = project["repository_id"]
    # bool is an int subclass; a JSON true must not pass as an id.
    assert type(value) is int and value > 0


def test_previous_repositories_are_the_names_the_code_accepts():
    # ACL-3192: the tracker's former names and github_repos.PREVIOUS_SOURCES are one list.
    sys.path.insert(0, str(ROOT))
    from src import github_repos
    project = _project()
    assert project["previous_repositories"] == list(github_repos.PREVIOUS_SOURCES)
    assert project["repository"] == github_repos.SOURCE
    assert project["repository_id"] == github_repos.SOURCE_ID


def test_repository_id_matches_the_live_repository():
    """In GitHub Actions the runner names the real repository id."""
    live = os.environ.get("GITHUB_REPOSITORY_ID")
    if not live:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("GitHub Actions must provide GITHUB_REPOSITORY_ID")
        pytest.skip("outside GitHub Actions; set GITHUB_REPOSITORY_ID to compare locally")
    assert _project()["repository_id"] == int(live)


def _pinned_engine():
    lock = json.loads((ROOT / "tracker/engine.json").read_text(encoding="utf-8"))
    override = os.environ.get("TASK_TRACKER_HOME")
    engine = Path(override) if override else ROOT / ".tracker-runtime" / lock["revision"]
    if not (engine / "tracker/model.py").is_file():
        pytest.skip("pinned tracker engine checkout is not present (CI validates it in delivery-check)")
    head = subprocess.run(["git", "-C", str(engine), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert head == lock["revision"], "TASK_TRACKER_HOME must be the exact pinned revision"
    return engine


def test_pinned_engine_accepts_the_config():
    engine = _pinned_engine()
    # -I keeps ACL's retained compatibility ``tracker`` package off the path.
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); from tracker import model; "
             "config = model.load_config(sys.argv[2]); print(config['project']['repository_id'])")
    result = subprocess.run([sys.executable, "-I", "-c", probe, str(engine), str(CONFIG)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(_project()["repository_id"])
