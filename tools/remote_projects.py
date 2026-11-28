"""OpenSSH-backed transport for remote project discovery and execution.

Remote projects deliberately keep only the SSH config alias and POSIX project root. The
client's OpenSSH configuration remains the source of credentials and host resolution.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import json
from pathlib import Path


_MAX_OUTPUT = 256 * 1024
_MAX_INPUT = 256 * 1024
_MAX_ENTRIES = 500
_DEFAULT_TIMEOUT = 30
_RUNNER_VERSION = "1"
_RUNNER_NAME = "hermes-remote-runner"
_METADATA_NAME = "metadata.json"
_REMOTE_CACHE_ROOT = ".cache/hermes/remote"


def _runner_script() -> str:
    """Small, versioned marker used by remote hosts; execution remains SSH-shell based."""
    return "#!/bin/sh\n# Hermes remote workspace runner v1\n# HERMES_REMOTE_RUNNER_1\nexec \"$@\"\n"


def bootstrap_remote_runtime(ssh_host: str, *, timeout: int = _DEFAULT_TIMEOUT,
                             config_path: Path | None = None) -> dict:
    """Create the versioned remote runner/cache outside the selected project.

    The mkdir/install sequence is atomic enough for concurrent sessions and is deliberately
    idempotent: an existing matching runner is left untouched. No project-root files are used.
    """
    if not str(ssh_host or "").strip():
        raise ValueError("SSH host is required")
    root = f"$HOME/{_REMOTE_CACHE_ROOT}/{_RUNNER_VERSION}"
    script = _runner_script()
    marker = f"HERMES_REMOTE_RUNNER_{_RUNNER_VERSION}"
    payload = script.replace("'", "'\\''")
    command = (
        f"umask 077; mkdir -p {root}; "
        f"if [ ! -f {root}/{_RUNNER_NAME} ] || ! grep -q {shlex.quote(marker)} {root}/{_RUNNER_NAME} 2>/dev/null; then "
        f"tmp={root}/.{_RUNNER_NAME}.tmp.$$; printf '%s' '{payload}' > \"$tmp\" && chmod 700 \"$tmp\" && mv -f \"$tmp\" {root}/{_RUNNER_NAME}; fi; "
        f"if [ ! -f {root}/{_METADATA_NAME} ] || ! grep -q 'version.*{_RUNNER_VERSION}' {root}/{_METADATA_NAME} 2>/dev/null; then meta={root}/.{_METADATA_NAME}.tmp.$$; printf '%s\\n' '{{\"version\":\"{_RUNNER_VERSION}\",\"runner\":\"{_RUNNER_NAME}\"}}' > \"$meta\" && chmod 600 \"$meta\" && mv -f \"$meta\" {root}/{_METADATA_NAME}; fi; "
        f"printf '%s\\n' {shlex.quote(marker)}"
    )
    args = ["ssh"]
    if config_path:
        args.extend(["-F", str(config_path)])
    args.extend(["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", str(ssh_host).strip(), command])
    result = subprocess.run(args, capture_output=True, text=True, input=None,
                            stdin=subprocess.DEVNULL,
                            timeout=max(1, min(int(timeout), 120)), check=False)
    if result.returncode:
        raise RuntimeError(_bounded(result.stderr.strip() or "remote runtime bootstrap failed"))
    return {"host": str(ssh_host).strip(), "version": _RUNNER_VERSION,
            "cache_root": f"$HOME/{_REMOTE_CACHE_ROOT}", "runner": f"{root}/{_RUNNER_NAME}",
            "metadata": f"{root}/{_METADATA_NAME}",
            "created_or_verified": marker in result.stdout}


class RemoteProjectFileOperations:
    """Core file-operations adapter for an explicitly bound remote project.

    The full local patch/search surface is intentionally not emulated over SSH yet. Unsupported
    methods return the normal result type with an explicit structured error instead of falling back
    to the local filesystem.
    """
    def __init__(self, transport: "RemoteProjectTransport"):
        self.transport = transport
        self.env = None
        self.cwd = transport.project_root

    def _path(self, path: str) -> str:
        raw = str(path or "").strip()
        if not raw.startswith("/"):
            raw = self.cwd.rstrip("/") + "/" + raw
        return normalize_remote_path(raw, root=self.cwd)

    @staticmethod
    def _unsupported(operation: str):
        from tools.file_operations_common import (ReadResult, WriteResult, PatchResult, SearchResult)
        cls = {"read_file": ReadResult, "write_file": WriteResult, "patch_replace": PatchResult,
               "patch_v4a": PatchResult, "delete_file": WriteResult, "move_file": WriteResult,
               "search": SearchResult}.get(operation, ReadResult)
        return cls(error=json.dumps({"code": "remote_unsupported", "operation": operation,
                                     "message": "operation is not yet supported for remote projects"}))

    def read_file(self, path: str, offset: int = 1, limit: int = 2000):
        from tools.file_operations_common import ReadResult
        try:
            result = self.transport.read_text(self._path(path))
            lines = result["content"].splitlines()
            start = max(1, int(offset)) - 1
            selected = lines[start:start + max(1, int(limit))]
            return ReadResult(content="\n".join(f"{i}|{line}" for i, line in enumerate(selected, start=start + 1)),
                              total_lines=len(lines), file_size=len(result["content"].encode()),
                              truncated=start + len(selected) < len(lines))
        except Exception as exc:
            return ReadResult(error=str(exc))

    def read_file_raw(self, path: str):
        from tools.file_operations_common import ReadResult
        try:
            result = self.transport.read_text(self._path(path))
            return ReadResult(content=result["content"], total_lines=result["content"].count("\n") + 1,
                              file_size=len(result["content"].encode()))
        except Exception as exc:
            return ReadResult(error=str(exc))

    def write_file(self, path: str, content: str, pre_content=None):
        from tools.file_operations_common import WriteResult
        try:
            result = self.transport.write_text(self._path(path), content)
            return WriteResult(bytes_written=result["bytes"])
        except Exception as exc:
            return WriteResult(error=str(exc))

    def patch_replace(self, *args, **kwargs): return self._unsupported("patch_replace")
    def patch_v4a(self, *args, **kwargs): return self._unsupported("patch_v4a")
    def delete_file(self, *args, **kwargs): return self._unsupported("delete_file")
    def move_file(self, *args, **kwargs): return self._unsupported("move_file")
    def search(self, *args, **kwargs): return self._unsupported("search")


def list_ssh_hosts(config_path: Path | None = None) -> list[str]:
    """Return concrete aliases from OpenSSH config, preserving file order."""
    path = config_path or (Path.home() / ".ssh" / "config")
    if not path.is_file():
        return []
    hosts: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if parts and parts[0].lower() == "host":
            hosts.extend(host for host in parts[1:] if "*" not in host and "?" not in host and host not in hosts)
    return hosts


def normalize_remote_path(path: str, *, root: str | None = None) -> str:
    """Normalize an absolute POSIX path and optionally confine it to ``root``."""
    raw = str(path or "").strip()
    if not raw.startswith("/"):
        raise ValueError("remote path must be absolute")
    normalized = os.path.normpath(raw)
    if root:
        base = os.path.normpath(str(root))
        if normalized != base and not normalized.startswith(base.rstrip("/") + "/"):
            raise ValueError("path is outside project root")
    return normalized


def _bounded(value: str, limit: int = _MAX_OUTPUT) -> str:
    return value[:limit]


class RemoteProjectTransport:
    """Bounded SSH operations rooted at one remote project directory."""

    def __init__(self, ssh_host: str, project_root: str, *, timeout: int = _DEFAULT_TIMEOUT,
                 max_entries: int = _MAX_ENTRIES, config_path: Path | None = None):
        if not ssh_host.strip():
            raise ValueError("SSH host is required")
        self.ssh_host = ssh_host.strip()
        self.project_root = normalize_remote_path(project_root)
        self.timeout = max(1, min(int(timeout), 120))
        self.max_entries = max(1, min(int(max_entries), _MAX_ENTRIES))
        self.config_path = config_path

    def _ssh(self, command: str, *, timeout: int | None = None, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        args = ["ssh"]
        if self.config_path:
            args.extend(["-F", str(self.config_path)])
        args.extend(["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", self.ssh_host, command])
        return subprocess.run(args, capture_output=True, text=True, input=input_text,
                              timeout=timeout or self.timeout, check=False)

    def list_directory(self, path: str | None = None) -> dict:
        target = normalize_remote_path(path or self.project_root, root=self.project_root)
        # NUL-free TSV is safe for ordinary names; names containing newlines are omitted by the parser.
        command = (
            f"find -- {shlex.quote(target)} -mindepth 1 -maxdepth 1 "
            "-printf '%y\\t%f\\n' | sort -k2,2 | head -n " + str(self.max_entries + 1)
        )
        result = self._ssh(command)
        if result.returncode:
            raise RuntimeError(_bounded(result.stderr.strip() or "remote directory listing failed"))
        entries = []
        for line in result.stdout.splitlines()[: self.max_entries]:
            kind, _, name = line.partition("\t")
            if not name or "/" in name or "\\" in name or kind not in {"d", "f", "l"}:
                continue
            entries.append({
                "name": name,
                "path": f"{target.rstrip('/')}/{name}",
                "kind": {"d": "directory", "f": "file", "l": "symlink"}[kind],
            })
        return {
            "host": self.ssh_host, "path": target, "entries": entries,
            "truncated": len(result.stdout.splitlines()) > self.max_entries,
        }

    def execute(self, command: str, *, cwd: str | None = None, timeout: int | None = None) -> dict:
        if not str(command or "").strip():
            raise ValueError("command must not be empty")
        target = normalize_remote_path(cwd or self.project_root, root=self.project_root)
        root = shlex.quote(self.project_root)
        quoted_target = shlex.quote(target)
        remote = (
            f"resolved=$(realpath -e -- {quoted_target}) && "
            f"case \"$resolved\" in {root}|{root}/*) ;; *) echo 'path is outside project root' >&2; exit 97;; esac && "
            f"cd -- \"$resolved\" && {command}"
        )
        result = self._ssh(remote, timeout=timeout)
        return {
            "host": self.ssh_host, "cwd": target, "stdout": _bounded(result.stdout),
            "stderr": _bounded(result.stderr), "returncode": result.returncode,
        }

    def read_text(self, path: str, *, max_bytes: int = _MAX_OUTPUT) -> dict:
        target = normalize_remote_path(path, root=self.project_root)
        root = shlex.quote(self.project_root)
        quoted = shlex.quote(target)
        command = (
            f"resolved=$(realpath -e -- {quoted}) && "
            f"case \"$resolved\" in {root}|{root}/*) ;; *) echo 'path is outside project root' >&2; exit 97;; esac && "
            f"cat -- \"$resolved\""
        )
        result = self._ssh(command, timeout=self.timeout)
        if result.returncode:
            raise RuntimeError(_bounded(result.stderr.strip() or "remote file read failed"))
        return {"host": self.ssh_host, "path": target, "content": _bounded(result.stdout, min(max_bytes, _MAX_OUTPUT))}

    def write_text(self, path: str, content: str) -> dict:
        """Write bounded UTF-8 text without allowing the path to leave the root."""
        target = normalize_remote_path(path, root=self.project_root)
        if len(content.encode("utf-8")) > _MAX_INPUT:
            raise ValueError("remote file content exceeds 256 KiB")
        root = shlex.quote(self.project_root)
        parent = shlex.quote(os.path.dirname(target) or self.project_root)
        quoted = shlex.quote(target)
        command = (
            f"mkdir -p -- {parent} && parent_real=$(realpath -e -- {parent}) && "
            f"case \"$parent_real\" in {root}|{root}/*) ;; *) echo 'path is outside project root' >&2; exit 97;; esac && "
            f"if [ -e {quoted} ]; then resolved=$(realpath -e -- {quoted}) && case \"$resolved\" in {root}|{root}/*) ;; *) echo 'path is outside project root' >&2; exit 97;; esac; fi && "
            f"cat > {quoted}"
        )
        result = self._ssh(command, input_text=content)
        if result.returncode:
            raise RuntimeError(_bounded(result.stderr.strip() or "remote file write failed"))
        return {"host": self.ssh_host, "path": target, "bytes": len(content.encode("utf-8"))}
