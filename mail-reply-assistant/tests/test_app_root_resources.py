"""Tests for app_root() resource resolution (issue #2).

In dev/editable installs, scaffold files (CLAUDE.md, policies/, templates/)
live at the repo root. In wheel installs (uv tool install, pipx, pip), they
are bundled inside the package as `_resources/`. app_root() must locate them
in either layout.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import mail_reply_assistant.paths as paths_mod
from mail_reply_assistant.paths import app_root


def test_app_root_returns_dir_with_scaffold_files() -> None:
    """app_root() must point at a dir containing CLAUDE.md / policies / templates."""
    root = app_root()
    assert (root / "CLAUDE.md").is_file()
    assert (root / "policies").is_dir()
    assert (root / "templates").is_dir()


def test_app_root_prefers_bundled_resources(tmp_path: Path, monkeypatch) -> None:
    """When `_resources/` exists next to the package, app_root() returns it.

    This simulates the wheel-install layout where the repo root is not
    available but resources are bundled inside the package.
    """
    pkg_dir = tmp_path / "fake_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")

    resources = pkg_dir / "_resources"
    resources.mkdir()
    (resources / "CLAUDE.md").write_text("BUNDLED", encoding="utf-8")
    (resources / "policies").mkdir()
    (resources / "templates").mkdir()

    fake_paths_file = pkg_dir / "paths.py"
    fake_paths_file.write_text("", encoding="utf-8")

    monkeypatch.setattr(paths_mod, "__file__", str(fake_paths_file))
    assert app_root() == resources


def test_app_root_falls_back_to_repo_root_when_no_bundle(
    tmp_path: Path, monkeypatch
) -> None:
    """Without `_resources/`, app_root() falls back to parents[2] (repo root)."""
    # Layout: tmp/repo/src/pkg/paths.py ; resources at tmp/repo
    repo = tmp_path / "repo"
    pkg_dir = repo / "src" / "pkg"
    pkg_dir.mkdir(parents=True)
    fake_paths_file = pkg_dir / "paths.py"
    fake_paths_file.write_text("", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("REPO", encoding="utf-8")
    (repo / "policies").mkdir()
    (repo / "templates").mkdir()

    monkeypatch.setattr(paths_mod, "__file__", str(fake_paths_file))
    assert app_root() == repo
