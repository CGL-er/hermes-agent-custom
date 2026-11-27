# Remote SSH projects

Desktop project creation supports two locations:

- **Local** stores the selected local folders and preserves the existing project behavior.
- **Remote SSH** stores an OpenSSH config alias (`ssh_host`) and an absolute remote root (`remote_path`). Credentials, usernames, ports, keys, proxy jumps, and host resolution stay in the gateway user's `~/.ssh/config` and OpenSSH agent; Hermes does not copy or persist secrets.

Remote creation loads concrete aliases from `~/.ssh/config` (wildcard-only entries are omitted) and browses directories through OpenSSH. Directory listings are bounded and return structured entries. Remote project reads, writes, and command execution are exposed through the project RPC transport and are confined to the persisted remote root; command output and text file transfers are bounded.

## Current boundaries

- The project dialog is the supported creation and browsing surface. Existing Local projects are unchanged.
- The general AI terminal/file tools still follow the session terminal backend and do not automatically switch to a remote project's SSH alias merely because the sidebar project is selected. This is intentional: silently falling back to Local would be unsafe. Future routing must bind a session's execution backend explicitly to the project's transport.
- Remote project creation does not create a directory. The selected root must already exist and be readable by the configured SSH account.
- Git worktrees, repository discovery, kanban worktrees, and native file-manager reveal actions remain local-only until they gain explicit remote implementations.
- The remote transport uses non-interactive OpenSSH (`BatchMode=yes`); password prompts, interactive 2FA, and agent approval dialogs are unsupported in this MVP.

The backend returns structured errors for unsupported or invalid remote operations rather than executing them on the local host.
