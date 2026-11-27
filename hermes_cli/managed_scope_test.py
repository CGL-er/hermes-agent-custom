import os
from pathlib import Path

import pytest

from hermes_cli import managed_scope


def test_write_managed_files_uses_sudo_atomic_install_without_leaking_password(tmp_path, monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(Path(command[-2]).read_bytes())
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(managed_scope.subprocess, "run", fake_run)
    monkeypatch.setenv("SUDO_PASSWORD", "not-for-output")
    monkeypatch.setattr(managed_scope, "get_managed_dir", lambda: tmp_path)

    managed_scope.write_managed_files({"providers": {"autodl": {"models": ["one"]}}}, {"AUTODL_KEY": "secret"})

    assert len(calls) == 2
    assert all(call[0][:3] == ["sudo", "-S", "install"] for call in calls)
    assert all(call[1]["input"] == b"not-for-output\n" for call in calls)
    assert (tmp_path / "config.yaml").read_text()
    assert "AUTODL_KEY=secret" in (tmp_path / ".env").read_text()
