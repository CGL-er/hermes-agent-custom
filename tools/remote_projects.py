"""OpenSSH-backed transport for remote project discovery and execution.

Remote projects deliberately keep only the SSH config alias and POSIX project root. The
client's OpenSSH configuration remains the source of credentials and host resolution.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path


_MAX_OUTPUT = 256 * 1024
_MAX_INPUT = 256 * 1024
_MAX_ENTRIES = 500
_DEFAULT_TIMEOUT = 30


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
        remote = f"cd -- {shlex.quote(target)} && {command}"
        result = self._ssh(remote, timeout=timeout)
        return {
            "host": self.ssh_host, "cwd": target, "stdout": _bounded(result.stdout),
            "stderr": _bounded(result.stderr), "returncode": result.returncode,
        }

    def read_text(self, path: str, *, max_bytes: int = _MAX_OUTPUT) -> dict:
        target = normalize_remote_path(path, root=self.project_root)
        result = self._ssh(f"cat -- {shlex.quote(target)}", timeout=self.timeout)
        if result.returncode:
            raise RuntimeError(_bounded(result.stderr.strip() or "remote file read failed"))
        return {"host": self.ssh_host, "path": target, "content": _bounded(result.stdout, max_bytes)}

    def write_text(self, path: str, content: str) -> dict:
        """Write bounded UTF-8 text without allowing the path to leave the root."""
        target = normalize_remote_path(path, root=self.project_root)
        if len(content.encode("utf-8")) > _MAX_INPUT:
            raise ValueError("remote file content exceeds 256 KiB")
        result = self._ssh(f"cat > {shlex.quote(target)}", input_text=content)
        if result.returncode:
            raise RuntimeError(_bounded(result.stderr.strip() or "remote file write failed"))
        return {"host": self.ssh_host, "path": target, "bytes": len(content.encode("utf-8"))}
