from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_cli import projects_db as pdb
from tools.remote_projects import (
    RemoteProjectTransport,
    list_ssh_hosts,
    normalize_remote_path,
)


def test_ssh_config_hosts_excludes_wildcards_and_comments(tmp_path: Path):
    config = tmp_path / "config"
    config.write_text("Host 4gpu\n  HostName gpu.example\nHost *.example\nHost dev box\n")

    assert list_ssh_hosts(config) == ["4gpu", "dev", "box"]


def test_normalize_remote_path_rejects_relative_and_parent_escape():
    assert normalize_remote_path("/srv/project/./src", root="/srv/project") == "/srv/project/src"
    with pytest.raises(ValueError, match="outside project root"):
        normalize_remote_path("/srv/project/../etc", root="/srv/project")
    with pytest.raises(ValueError, match="absolute"):
        normalize_remote_path("relative", root="/srv/project")


def test_transport_list_directory_returns_bounded_structured_result(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return type("Result", (), {"returncode": 0, "stdout": "d\tsrc\nf\tREADME.md\n", "stderr": ""})()

    monkeypatch.setattr("tools.remote_projects.subprocess.run", fake_run)
    transport = RemoteProjectTransport("4gpu", "/srv/project", max_entries=10)

    result = transport.list_directory("/srv/project")

    assert result == {
        "host": "4gpu",
        "path": "/srv/project",
        "entries": [
            {"name": "src", "path": "/srv/project/src", "kind": "directory"},
            {"name": "README.md", "path": "/srv/project/README.md", "kind": "file"},
        ],
        "truncated": False,
    }
    assert calls[0][1]["timeout"] <= 30


def test_transport_write_text_is_bounded_and_confined(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("tools.remote_projects.subprocess.run", fake_run)
    transport = RemoteProjectTransport("4gpu", "/srv/project")

    result = transport.write_text("/srv/project/notes.txt", "hello")

    assert result["bytes"] == 5
    assert calls[0][1]["input"] == "hello"
    with pytest.raises(ValueError, match="outside project root"):
        transport.write_text("/etc/notes.txt", "no")
    with pytest.raises(ValueError, match="256 KiB"):
        transport.write_text("/srv/project/large", "x" * (256 * 1024 + 1))


def test_transport_exec_runs_in_confined_project_root(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return type("Result", (), {"returncode": 0, "stdout": "ok\n", "stderr": ""})()

    monkeypatch.setattr("tools.remote_projects.subprocess.run", fake_run)
    transport = RemoteProjectTransport("4gpu", "/srv/project")

    result = transport.execute("printf ok", cwd="/srv/project/src")

    assert result == {"host": "4gpu", "cwd": "/srv/project/src", "stdout": "ok\n", "stderr": "", "returncode": 0}
    assert "cd -- /srv/project/src" in calls[0][-1]
    with pytest.raises(ValueError, match="outside project root"):
        transport.execute("pwd", cwd="/etc")


def test_remote_project_metadata_roundtrip(tmp_path: Path):
    conn = pdb.connect(db_path=tmp_path / "projects.db")
    try:
        pid = pdb.create_project(
            conn, name="GPU work", project_type="remote", ssh_host="4gpu", remote_path="/srv/project"
        )
        project = pdb.get_project(conn, pid)
        assert project is not None
        assert project.project_type == "remote"
        assert project.ssh_host == "4gpu"
        assert project.remote_path == "/srv/project"
        assert project.primary_path == "/srv/project"
        assert json.loads(json.dumps(project.to_dict()))["ssh_host"] == "4gpu"
    finally:
        conn.close()
