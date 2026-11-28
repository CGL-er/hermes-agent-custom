# Remote SSH projects

Desktop project creation supports two locations:

- **Local** stores the selected local folders and preserves the existing project behavior.
- **Remote SSH** stores an OpenSSH config alias (`ssh_host`) and an absolute remote root (`remote_path`). Credentials, usernames, ports, keys, proxy jumps, and host resolution stay in the gateway user's `~/.ssh/config` and OpenSSH agent; Hermes does not copy or persist secrets.

Remote creation loads concrete aliases from `~/.ssh/config` (wildcard-only entries are omitted) and browses directories through OpenSSH. Directory listings are bounded and return structured entries. Remote project reads, writes, and command execution are exposed through the project RPC transport and are confined to the persisted remote root; command output and text file transfers are bounded.

## Runtime binding

When a remote project is explicitly activated for a chat, the gateway binds that session to the persisted remote project identity (`project_id`, SSH alias, and root). The core AI-facing `read_file`, `write_file`, and foreground `terminal` operations then use the remote transport; they do not silently execute on the local host. The session row stores the remote identity in `model_config.remote_project`, and resume restores it. Bootstrap creates a versioned runner and metadata under `~/.cache/hermes/remote/<version>/` on the target host, never under the project root, and uses private temporary files plus atomic renames.

Remote bindings fail closed when bootstrap or SSH is stale: operations return structured `remote_stale` errors. Patch, search, delete/move, background/PTY terminal jobs, git/worktree operations, repository discovery, kanban worktrees, and native file-manager reveal remain unsupported and return explicit `remote_unsupported` errors. Remote paths are normalized and checked against the persisted root locally and via remote `realpath` checks before read/write/exec.

## Current boundaries

- The project dialog is the supported creation and browsing surface. Existing Local projects are unchanged.
- Remote project creation does not create a directory. The selected root must already exist and be readable by the configured SSH account.
- The remote transport uses non-interactive OpenSSH (`BatchMode=yes`); password prompts, interactive 2FA, and agent approval dialogs are unsupported in this MVP.

The backend returns structured errors for unsupported or invalid remote operations rather than executing them on the local host.
