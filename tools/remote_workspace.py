"""Explicit remote-project runtime bindings.

Bindings are keyed by Hermes task/session ids and are only installed by an explicit project
selection. Local projects never enter this registry and keep the existing execution paths.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass

from tools.remote_projects import (RemoteProjectFileOperations, RemoteProjectTransport,
                                   bootstrap_remote_runtime, normalize_remote_path)


@dataclass(frozen=True)
class RemoteWorkspace:
    project_id: str
    project_type: str
    ssh_host: str
    remote_path: str
    bootstrap: dict | None = None
    error: str | None = None

    @property
    def transport(self) -> RemoteProjectTransport:
        return RemoteProjectTransport(self.ssh_host, self.remote_path)


_lock = threading.RLock()
_bindings: dict[str, RemoteWorkspace] = {}


def bind(task_id: str, project: dict) -> RemoteWorkspace:
    """Bind a selected remote project after validating all persisted identity fields."""
    key = str(task_id or "").strip()
    if not key:
        raise ValueError("remote workspace requires a task/session id")
    if project.get("project_type") != "remote":
        raise ValueError("only remote projects can be bound to a remote workspace")
    host, root = str(project.get("ssh_host") or "").strip(), str(project.get("remote_path") or "").strip()
    if not host or not root:
        raise ValueError("remote project is missing ssh_host or remote_path")
    # Fail closed before installing the binding. The remote cache is outside the project root.
    verified = bootstrap_remote_runtime(host)
    workspace = RemoteWorkspace(str(project.get("id") or ""), "remote", host, root, verified)
    with _lock:
        _bindings[key] = workspace
    return workspace


def restore(task_id: str, project: dict) -> RemoteWorkspace:
    """Restore a persisted binding; retain a stale binding so tools cannot fall back locally."""
    try:
        return bind(task_id, project)
    except Exception as exc:
        workspace = RemoteWorkspace(str(project.get("id") or ""), "remote",
                                    str(project.get("ssh_host") or ""), str(project.get("remote_path") or ""),
                                    error=str(exc))
        with _lock:
            _bindings[str(task_id or "").strip()] = workspace
        return workspace


def unbind(task_id: str) -> None:
    with _lock:
        _bindings.pop(str(task_id or "").strip(), None)


def get(task_id: str | None) -> RemoteWorkspace | None:
    with _lock:
        return _bindings.get(str(task_id or "").strip()) if task_id else None


def file_operations(task_id: str | None) -> RemoteProjectFileOperations | None:
    workspace = get(task_id)
    return RemoteProjectFileOperations(workspace.transport) if workspace else None


def remote_path(task_id: str | None, path: str) -> str:
    workspace = get(task_id)
    if workspace is None:
        raise ValueError("no remote workspace is bound")
    raw = str(path or "").strip()
    if not raw.startswith("/"):
        raw = workspace.remote_path.rstrip("/") + "/" + raw
    return normalize_remote_path(raw, root=workspace.remote_path)


def unsupported(operation: str, *, project_id: str = "") -> str:
    return json.dumps({"success": False, "error": {"code": "remote_unsupported", "operation": operation,
                       "project_id": project_id,
                       "message": "This operation is not supported for remote projects yet; use read_file, write_file, or terminal."}},
                      ensure_ascii=False)
