# TaskReady

[中文文档 (README.zh-CN.md)](README.zh-CN.md)

**TaskReady** is a lightweight Agent Skill (`taskready`) and zero-dependency Python 3.9+ pre-flight checker that verifies whether the **current AI agent session** actually has the readable inputs, writable output directories, discoverable commands, functional execution capability, and explicit user approvals required **before** starting a complex task.

## Why TaskReady?

In multi-step agent workflows, agents frequently assume they are ready based on weak proxies:

- A tool being installed on the machine ≠ discoverable in the current session ≠ able to execute the specific task.
- An account being logged in ≠ the current agent session having permission.
- A file path existing ≠ readable regular file.
- A directory existing ≠ writable without side effects.
- A verbal promise from an AI ≠ verifiable evidence.

TaskReady stops unverified assumptions from being treated as `PASS` by splitting deterministic local workspace checks (Python script) from host-native and functional smoke checks (direct current-session observation), and outputting a traceable, sanitized Markdown readiness report alongside the local checker's JSON result.

### Scope of V0.1.0

**Included:**
- One portable Agent Skill directory: `.agents/skills/taskready/` (`SKILL.md`, `scripts/taskready.py`, `references/check-contract.md`).
- Deterministic Python 3.9+ standard-library local checker (zero third-party packages).
- Clear workflow separating local checks from authorized host-session functional probes and human approvals.
- Reproducible `unittest` suite (`tests/test_taskready.py`) and synthetic example manifests (`examples/`).

**Explicitly out of scope (not included):**
- Web UI, MCP server, cloud service, database, telemetry, or billing.
- Account management, auto-login, credential reading, or cross-agent remote control.
- Auto-installing dependencies, auto-creating unauthorized directories, modifying OS/host permissions, or bypassing approvals.
- Production task execution (TaskReady checks readiness only).

## Installation (Project-Level)

For a **first-time installation**, copy the single Skill directory `.agents/skills/taskready` from this repository into your target project's `.agents/skills/` directory:

```sh
mkdir -p /path/to/your-project/.agents/skills
cp -R .agents/skills/taskready /path/to/your-project/.agents/skills/taskready
```

> If `/path/to/your-project/.agents/skills/taskready` already exists, remove the old copy first before running `cp -R` so you do not create a nested `taskready/taskready/` directory.

### Platform Support & Verification Status

TaskReady follows the [Agent Skills specification](https://agentskills.io/specification) using the standard project-level `.agents/skills/taskready/SKILL.md` layout.

| Component / Host | Invocation Convention | Current Verification Status (V0.1.0 Pre-Release) |
|---|---|---|
| Local Python checker (`scripts/taskready.py`) | `python3 "<skill-root>/scripts/taskready.py" ...` | Verified on macOS arm64, Python 3.9.6 (`unittest` 29/29 passing, including TOCTOU and privacy regression tests) |
| Antigravity (project workspace) | `/taskready` or matching task readiness prompt | Founder reported native discovery, explicit invocation, READY and a successful text-only negative check; raw session traces not archived here. |
| Codex (project workspace) | `$taskready` or matching task readiness prompt | Founder reported native discovery, explicit invocation, READY and a successful text-only negative check; raw session traces not archived here. |
| GitHub Actions CI (`.github/workflows/test.yml`) | Push / PR workflow | Workflow added; **live CI run pending public repository push** |

> Only explicitly verified environments are claimed above. Do not assume compatibility on untested hosts without running a local trial first.

## Quick Start (Local Checker Examples)

All examples below use a clean temporary workspace so your repository stays untouched.

### 1. Prepare a Clean Synthetic Workspace

```sh
TMP_WS="$(mktemp -d)"
mkdir -p "$TMP_WS/fixtures" "$TMP_WS/out"
printf 'hello taskready\n' > "$TMP_WS/fixtures/sample.txt"
```

### 2. Example: `READY` (Exit Code `0`)

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/ready.json
echo "exit=$?"
```

All required local checks (`file_readable`, `directory_exists`, `directory_write_probe`, `command_discoverable`) pass inside `$TMP_WS`, producing `"local_verdict": "READY"` and exit code `0`.

### 3. Example: `BLOCKED` (Exit Code `1`)

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/blocked.json
echo "exit=$?"
```

Required input file, output directory, and executable are missing. TaskReady does **not** create the missing directory or install the missing tool; it outputs `"local_verdict": "BLOCKED"` and exit code `1`.

### 4. Example: `NEEDS_ACTION` — Why Command Discovery Is Not Enough (Exit Code `2`)

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/needs-action.json
echo "exit=$?"
```

Even though `python3` is discovered on `PATH` (`PASS`), `examples/needs-action.json` includes two required `host_native_or_functional` checks:
- `functional-smoke` (`NOT_TESTED`): finding a binary via `shutil.which` does not prove task execution, codecs, flags, or runtime permissions work.
- `external-action-approval` (`NEEDS_APPROVAL`): external writes or publications require explicit user approval.

The local checker therefore exits with `2` (`NEEDS_ACTION`). When invoked through the Skill in an agent session, the agent runs only authorized, minimal smoke probes in the current session, preserves `NEEDS_APPROVAL` for unapproved external actions, and produces the final Markdown readiness report.

### 5. Clean Up the Temporary Workspace

```sh
rm -rf "$TMP_WS"
```

## Script CLI, Manifest Schema & Status Model

### Command-Line Interface

- Minimum Python version: **Python 3.9+** (standard library only).
- Entrypoint:

```sh
python3 "<skill-root>/scripts/taskready.py" --workspace "<authorized-workspace>" --manifest "<manifest.json>"
```

- `stdout`: Deterministic UTF-8 JSON (valid JSON even on errors).
- `stderr`: Concise sanitized error diagnostics only.

### Frozen Check Types (`schema_version = 1`)

See [.agents/skills/taskready/references/check-contract.md](.agents/skills/taskready/references/check-contract.md) for full field rules.

| Check Type | Purpose | Scope Limit |
|---|---|---|
| `file_readable` | Verifies regular file exists inside workspace and can be opened/read (samples up to 64 bytes; never prints content) | Does not validate file content semantics |
| `directory_exists` | Verifies directory exists inside workspace | Does **not** prove write access |
| `directory_write_probe` | Atomically creates a unique temp file (`O_CREAT \| O_EXCL \| O_NOFOLLOW` via `dir_fd` on POSIX; `mkstemp` fallback elsewhere), writes/reads synthetic bytes, and deletes only that file | Never auto-creates missing dirs; never overwrites existing files; reports cleanup failures |
| `command_discoverable` | Checks `PATH` via `shutil.which` without executing the command | Proves discovery only—never proves task functionality |
| `host_native_or_functional` | Declares a host-native tool check, functional smoke probe, or approval-gated action | Local script emits `NOT_TESTED` or `NEEDS_APPROVAL`; host session must verify directly |

### Statuses & Exit Codes

- Per-check statuses: `PASS`, `FAIL`, `NOT_TESTED`, `NEEDS_APPROVAL`.
- Verdict precedence: **`BLOCKED` > `NEEDS_ACTION` > `READY`**.
- Optional check failures appear in `warnings` and never hide required failures.

| Exit Code | `local_verdict` | Meaning |
|---|---|---|
| `0` | `READY` | All required checks in the local manifest passed |
| `1` | `BLOCKED` | At least one required check failed |
| `2` | `NEEDS_ACTION` | No required failures, but at least one required check is `NOT_TESTED` or `NEEDS_APPROVAL` |
| `3` | `ERROR` | Invalid CLI arguments, invalid manifest, security boundary rejection, or runtime error |

## How It Works & Known Limitations

1. **Workflow guide, not a sandbox or permission enforcement engine:** An Agent Skill guides compliant agents; it cannot force every host or model to load or obey its instructions.
2. **Script cannot prove host capabilities:** `taskready.py` intentionally cannot inspect host-native tools, browser/MCP sessions, logins, or user approvals.
3. **Point-in-time evidence only:** Readiness results reflect only the exact checks executed in the current session at check time. Passing pre-flight checks does not guarantee full production will succeed if files, permissions, quotas, or network conditions change.
4. **Concurrency:** The local checker relies on OS/host permissions and does not claim OS-level transactional isolation against concurrent untrusted filesystem edits.

## Security, OS Containment & Privacy

### Path Containment by Operating System

- **Explicit `--manifest` vs. `--workspace` scope**: `--manifest` is an explicit caller-supplied path that **may reside outside `--workspace`** (for example, running `--workspace "$TMP_WS" --manifest examples/ready.json`). All local file and directory checks inside the manifest are confined strictly to `--workspace`.
- **POSIX with `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` (macOS / Linux)**: `taskready.py` opens the workspace root as a directory descriptor (`ws_fd`), walks each relative path component with `O_NOFOLLOW`, re-walks in-workspace symlinks inside `ws_fd`, and performs file reads as well as atomic probe creation (`O_CREAT | O_EXCL | O_NOFOLLOW`), read-back, and `unlink` via `dir_fd` (reported as `path_containment_mode: "posix_dir_fd_nofollow"`). This mitigates path-component symlink-swap TOCTOU races within user-space Python.
- **Windows / platforms without `dir_fd` + `O_NOFOLLOW`**: Falls back to canonical `realpath` + `commonpath` checks (`path_containment_mode: "realpath_fallback"`). This fallback does **not** provide descriptor-pinned TOCTOU mitigation, and Windows symlink/junction behavior has not been tested in V0.1.0.
- **Remaining OS limits (all platforms)**: TaskReady is a user-space pre-flight checker, **not** an OS or kernel permission sandbox. Without kernel-level containment (such as Linux `openat2(RESOLVE_BENEATH)` or OS/container sandboxing), a concurrent same-user process that renames an already-opened directory outside the workspace or alters files concurrently remains outside user-space Python's isolation guarantee. Always rely on host and OS permissions for real isolation.
- **Rejected inputs (exit code `3`, zero out-of-workspace I/O)**: Absolute paths, `~` paths, `..` traversal, backslashes, control characters, symlinks resolving outside `--workspace` (including relative escapes and dangling symlinks), and shell metacharacters in command names.
- **Zero execution / zero network**: Zero network requests, zero `eval`/`exec`, zero `shell=True`, zero subprocess execution of manifest strings.

### Privacy & Sanitization Scope

- **Never emitted by `taskready.py`**: Resolved host `--workspace` path, `--manifest` path, `shutil.which` binary paths, file contents, secrets, environment variable values, OAuth tokens, cookies, or user home directories. Rejected traversal paths and invalid IDs are not echoed in error output.
- **Fields that DO appear in output**: `task_id`, `goal`, `description`, `action_needed`, and relative workspace `path` values appear in JSON output (and Markdown reports) by design.
- **Defense-in-depth + caller responsibility**: `taskready.py` strictly rejects path-like or token-like `task_id` / check `id` values (exit code `3`) and redacts common absolute POSIX/Windows paths, `file://` URIs, URL query strings/userinfo, and common secret/token formats in `goal` / `description` / `action_needed` (emitting a warning). However, automated regex redaction cannot guarantee catching every private string (such as personal names or project codenames inside relative filenames); **callers must sanitize manifest fields and filenames before running TaskReady**.
- All bundled examples and tests use synthetic, privacy-free data.

## Running Tests & Contributing

Run the full standard-library test suite from the repository root:

```sh
python3 -m unittest discover -s tests -v
```

### Reporting Issues & Contributing

When opening an issue or pull request, please include:
- OS, architecture, and `python3 --version`
- Host agent name/version (if reporting Skill behavior)
- Minimal sanitized manifest and exact command/exit code to reproduce (do not include private paths, credentials, or user files)
- Expected vs. actual behavior

Keep contributions within the project's safety boundaries: stdlib-only checker, no auto-remediation, no secret access, and full `unittest` coverage.

## License & Maintainer

Licensed under the [MIT License](LICENSE).

- Copyright © 2026 KX Studio.
