"""Focused contract and routing tests for explicit remote session bindings."""

import json
from types import SimpleNamespace
from tools import file_tools, remote_workspace, terminal_tool
from tui_gateway import server


PROJECT = {
    "id": "remote:gpu",
    "project_type": "remote",
    "ssh_host": "gpu.example",
    "remote_path": "/srv/project",
}


def _workspace(**kwargs):
    values = {"project_id": PROJECT["id"], "project_type": PROJECT["project_type"],
              "ssh_host": PROJECT["ssh_host"], "remote_path": PROJECT["remote_path"]}
    values.update(kwargs)
    return remote_workspace.RemoteWorkspace(**values)


def _live(monkeypatch, session_id="runtime-1", session_key="stored-1"):
    sessions = {session_id: {"session_key": session_key, "remote_project": None, "running": False}}
    monkeypatch.setattr(server, "_sessions", sessions)
    monkeypatch.setattr(server, "_persist_live_session_runtime", lambda _session: None)
    monkeypatch.setattr(server, "_emit_session_info_for_session", lambda *_args: None)
    return sessions[session_id]


def test_session_workspace_bind_propagates_only_safe_workspace_metadata(monkeypatch):
    live = _live(monkeypatch)
    workspace = _workspace(bootstrap={"version": "1"})
    monkeypatch.setattr(remote_workspace, "restore", lambda _key, _project: workspace)

    response = server._methods["session.workspace.bind"]("rid", {
        "session_id": "runtime-1", "project": {**PROJECT, "secret": "must-not-leak"},
    })

    assert "result" in response, response
    result = response["result"]
    assert result["bound"] is True
    assert result["workspace"] == {
        "project_id": "remote:gpu", "project_type": "remote", "ssh_host": "gpu.example",
        "remote_root": "/srv/project", "workdir": "/srv/project", "transport": "ssh",
        "capabilities": {"file": ["read_file", "write_file"], "terminal": ["foreground"]},
    }
    assert "secret" not in json.dumps(result)
    assert live["remote_project"] == PROJECT
    assert remote_workspace.get("runtime-1") is workspace


def test_session_workspace_bind_rejects_invalid_and_local_identity(monkeypatch):
    _live(monkeypatch)
    for project in ({**PROJECT, "project_type": "local"}, {**PROJECT, "ssh_host": "bad host"},
                    {**PROJECT, "remote_path": "relative"}):
        response = server._methods["session.workspace.bind"]("rid", {
            "session_id": "runtime-1", "project": project,
        })
        assert response["error"]["data"]["code"] == "invalid_workspace", response


def test_session_workspace_bind_persists_stored_session_identity(monkeypatch):
    class Sessions:
        def __init__(self):
            self.saved = None

        def get(self, _key):
            return type("Row", (), {"model_config": {"model": "test-model"}, "model": "test-model"})()

        def replace_session_config(self, key, command):
            self.saved = (key, command)

    sessions = Sessions()
    persistence = SimpleNamespace(sessions=sessions)
    monkeypatch.setattr(server, "_profile_db", lambda _params, writer=False: _null_context(object()))
    monkeypatch.setattr(server, "_persistence_for", lambda _db: _null_context(persistence))
    workspace = _workspace()
    monkeypatch.setattr(remote_workspace, "restore", lambda _key, _project: workspace)

    response = server._methods["session.workspace.bind"]("rid", {"session_key": "stored-1", "project": PROJECT})

    assert response["result"]["bound"] is True
    key, command = sessions.saved
    assert key == "stored-1"
    assert command.model_config["remote_project"] == PROJECT


def _null_context(value):
    class Context:
        def __enter__(self):
            return value

        def __exit__(self, *_args):
            return False

    return Context()


def test_stale_binding_is_returned_as_error_and_keeps_remote_guard(monkeypatch):
    _live(monkeypatch)
    stale = _workspace(error="SSH offline")
    monkeypatch.setattr(remote_workspace, "restore", lambda _key, _project: stale)

    response = server._methods["session.workspace.bind"]("rid", {
        "session_id": "runtime-1", "project": PROJECT,
    })

    assert response["error"]["data"]["code"] == "remote_stale"
    assert remote_workspace.get("runtime-1") is stale
    assert json.loads(file_tools.patch_tool(mode="replace", path="x", old_string="a", new_string="b",
                                             task_id="runtime-1"))["error"]["code"] == "remote_stale"


def test_remote_unsupported_operations_never_fall_back_to_local(monkeypatch):
    workspace = _workspace()
    remote_workspace.attach("runtime-unsupported", workspace)
    try:
        for result in (
            file_tools.patch_tool(mode="replace", path="x", old_string="a", new_string="b",
                                  task_id="runtime-unsupported"),
            file_tools.search_tool("needle", task_id="runtime-unsupported"),
            terminal_tool.terminal_tool("printf local", background=True, task_id="runtime-unsupported"),
        ):
            payload = json.loads(result)
            assert payload["error"]["code"] == "remote_unsupported", payload
    finally:
        remote_workspace.unbind("runtime-unsupported")


def test_local_fallback_remains_local_when_no_remote_binding(tmp_path, monkeypatch):
    path = tmp_path / "local.txt"
    path.write_text("local", encoding="utf-8")
    remote_workspace.unbind("local-runtime")
    result = json.loads(file_tools.read_file_tool(str(path), task_id="local-runtime"))
    assert "local" in result.get("content", "")