"""Explicit remote-project runtime bindings.

Bindings are keyed by Hermes task/session ids and are only installed by an explicit project
selection. Local projects never enter this registry and keep the existing execution paths.
"""
from __future__ import annotations

import json
import re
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

    def context(self) -> dict:
        """Small transport-neutral context inherited by future delegated workers.

        ``workdir`` is deliberately the remote root, never the gateway process cwd.
        ``transport`` is a capability label, not credentials or an SSH command.
        """
        return {
            "project_id": self.project_id,
            "project_type": self.project_type,
            "ssh_host": self.ssh_host,
            "remote_root": self.remote_path,
            "workdir": self.remote_path,
            "transport": "ssh",
            "capabilities": {"file": ["read_file", "write_file"], "terminal": ["foreground"]},
        }


_lock = threading.RLock()
_bindings: dict[str, RemoteWorkspace] = {}
_SAFE_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@%+,-]{0,255}$")


def bind(task_id: str, project: dict) -> RemoteWorkspace:
    """Bind a selected remote project after validating all persisted identity fields."""
    key = str(task_id or "").strip()
    if not key:
        raise ValueError("remote workspace requires a task/session id")
    if not isinstance(project, dict) or project.get("project_type") != "remote":
        raise ValueError("only remote projects can be bound to a remote workspace")
    project_id = str(project.get("id") or "").strip()
    host, root = str(project.get("ssh_host") or "").strip(), str(project.get("remote_path") or "").strip()
    if not project_id or not host or not root or not _SAFE_HOST.fullmatch(host):
        raise ValueError("remote project identity requires id, safe ssh_host, and remote_path")
    root = normalize_remote_path(root)
    # Fail closed before installing the binding. The remote cache is outside the project root.
    verified = bootstrap_remote_runtime(host)
    workspace = RemoteWorkspace(project_id, "remote", host, root, verified)
    with _lock:
        _bindings[key] = workspace
    return workspace


def restore(task_id: str, project: dict) -> RemoteWorkspace:
    """Restore a persisted binding; retain a stale binding so tools cannot fall back locally."""
    key = str(task_id or "").strip()
    if not key:
        raise ValueError("remote workspace requires a task/session id")
    try:
        return bind(task_id, project)
    except Exception as exc:
        raw = project if isinstance(project, dict) else {}
        workspace = RemoteWorkspace(str(raw.get("id") or ""), "remote",
                                    str(raw.get("ssh_host") or ""), str(raw.get("remote_path") or ""),
                                    error=str(exc))
        with _lock:
            _bindings[key] = workspace
        return workspace


def attach(task_id: str, workspace: RemoteWorkspace) -> RemoteWorkspace:
    """Attach an already-verified binding to another runtime/durable session key."""
    key = str(task_id or "").strip()
    if not key:
        raise ValueError("remote workspace requires a task/session id")
    with _lock:
        _bindings[key] = workspace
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


def context(task_id: str | None) -> dict | None:
    """Return safe workspace metadata for delegation/spawn context propagation."""
    workspace = get(task_id)
    return workspace.context() if workspace is not None and not workspace.error else None


def unsupported(operation: str, *, project_id: str = "") -> str:
    return json.dumps({"success": False, "error": {"code": "remote_unsupported", "operation": operation,
                       "project_id": project_id,
                       "message": "This operation is not supported for remote projects yet; use read_file, write_file, or terminal."}},
                      ensure_ascii=False)
