# TaskReady Check Contract (Schema v1)

This document defines the frozen V0.1 data contract, state model, exit codes, security boundaries, and report structure for TaskReady.

## 1. Local Checker Invocation

Always resolve the script path from the loaded skill root (do not assume the current working directory equals the skill root):

```sh
python3 "<skill-root>/scripts/taskready.py" --workspace "<authorized-workspace>" --manifest "<manifest.json>"
```

- `stdout`: Deterministic UTF-8 JSON (valid JSON even on error exit code `3`).
- `stderr`: Short sanitized diagnostic lines only (no raw secrets, tokens, file contents, or stack traces).
- The script never writes reports automatically; if the user wants a report saved, create a new file in an authorized directory without overwriting existing files.

## 2. Manifest Schema (`schema_version = 1`)

Top-level JSON object (unknown fields are rejected):

| Field | Type | Required | Rules |
|---|---|---|---|
| `schema_version` | integer | Yes | Must be `1` (booleans rejected). |
| `task_id` | string | Yes | Non-empty sanitized identifier, max 128 chars; no whitespace, control characters, `/`, `\`, `:`, `?`, `&`, `#`, leading `.`/`~`, or secret-like tokens. |
| `goal` | string | Yes | Non-empty, max 500 chars, no control characters. Callers must pre-sanitize; common absolute paths, URL queries/auth, and secret formats are redacted with a warning. |
| `checks` | array | Yes | Non-empty list of check objects; must contain at least one check with `required: true`. |

Common check fields (unknown fields are rejected):

| Field | Type | Required | Rules |
|---|---|---|---|
| `id` | string | Yes | Unique across `checks`, non-empty sanitized identifier, max 128 chars; no whitespace, control characters, `/`, `\`, `:`, `?`, `&`, `#`, leading `.`/`~`, or secret-like tokens. |
| `type` | string | Yes | One of the 5 frozen check types below. |
| `required` | boolean | Yes | Strictly JSON boolean (`true` or `false`). |
| `description` | string | Conditional | Optional on local checks; **required** on `host_native_or_functional` (max 500 chars; callers must pre-sanitize; defense-in-depth redaction applies). |

### Frozen Check Types

1. `file_readable`
   - Required field: `path` (relative path inside `--workspace`).
   - Behavior: Verifies a regular file exists inside workspace and can actually be opened and read (samples up to 64 bytes; never outputs file content).
   - Scope limit: Does not validate file format or business semantics.

2. `directory_exists`
   - Required field: `path` (relative path inside `--workspace`; `.` refers to workspace root).
   - Behavior: Verifies target exists and is a directory.
   - Scope limit: Does **not** prove write permission.

3. `directory_write_probe`
   - Required field: `path` (relative path inside `--workspace`; `.` refers to workspace root).
   - Behavior: Requires the directory to already exist (never auto-creates missing directories). On POSIX with `dir_fd` + `O_NOFOLLOW`, opens the directory descriptor and atomically creates a uniquely named temporary file (`O_CREAT | O_EXCL | O_NOFOLLOW`), writes/reads synthetic bytes, and unlinks only that file via `dir_fd`. On platforms without `dir_fd`, falls back to `tempfile.mkstemp`. Cleanup failure is reported explicitly as `FAIL`.
   - Scope limit: Never overwrites existing files; does not guarantee future disk space or OS-level isolation against same-user concurrent directory renames.

4. `command_discoverable`
   - Required field: `command` (executable name only; rejects path separators, whitespace, shell metacharacters, control characters, leading `-`, `.`, `..`).
   - Behavior: Uses standard-library `shutil.which` to check whether the executable is discoverable on `PATH`. Never executes the command and never installs missing tools.
   - Scope limit: Proves command discovery only—never proves task functionality, version compatibility, codecs, or authorization.

5. `host_native_or_functional`
   - Required field: `description` (what host-native tool or functional smoke check must be verified).
   - Optional fields:
     - `requires_approval` (boolean, default `false`): when `true`, the local checker reports `NEEDS_APPROVAL`; otherwise `NOT_TESTED`.
     - `action_needed` (string): explicit user action or host probe required.
   - Behavior: The local checker never claims access to host tools, logins, or approvals. The host agent must run a task-specific, minimal, authorized smoke test in the **current session** and record direct observation.

## 3. Path, OS Containment & Privacy Boundaries

- **Manifest location vs. check scope**: `--manifest` is an explicit caller-supplied file path and **may reside outside `--workspace`**. All local file/directory checks inside the manifest are confined strictly to `--workspace`.
- **OS-dependent containment capabilities**:
  - **POSIX with `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` (macOS / Linux)**: Anchors traversal at an opened workspace root directory descriptor (`ws_fd`), opens each component with `O_NOFOLLOW` (never letting the kernel follow symlinks implicitly), resolves in-workspace symlinks via `readlink` back inside `ws_fd`, and performs file reads and write-probe create/read/unlink via `dir_fd`. Reported as `environment.path_containment_mode = "posix_dir_fd_nofollow"`.
  - **Windows / non-`dir_fd` platforms**: Falls back to canonical `realpath` + `commonpath` checks (`"realpath_fallback"`), which do not provide descriptor-pinned TOCTOU mitigation; Windows symlink/junction behavior is untested in V0.1.
  - **Remaining limits (all OSes)**: TaskReady is a user-space pre-flight checker, **not** an OS/kernel sandbox. Without kernel-enforced isolation (e.g., `openat2(RESOLVE_BENEATH)` or OS sandbox permissions), a concurrent same-user process renaming an already-opened directory out of the workspace remains outside user-space Python's boundary.
- Rejected with exit code `3` (zero I/O outside workspace; rejected raw paths and invalid IDs are not echoed):
  - Absolute paths, `~` paths, drive prefixes, backslashes, `..` traversal segments, NUL or control characters.
  - Symlinks (including intermediate components, relative `..` escapes, or dangling symlinks) that resolve outside `--workspace`.
  - Malformed command names or shell injection strings.
  - Path-like or sensitive `task_id` / check `id` values, unknown manifest fields, duplicate check IDs, unknown check types, empty `checks`, or manifests with zero required checks.
- **Privacy scope**: `taskready.py` never emits its resolved `--workspace`, `--manifest`, or `shutil.which` host paths, and never reads file contents into output, secrets, environment variable values, OAuth tokens, cookies, or user home directories. Relative workspace `path` values appear in check targets by design, and `goal` / `description` / `action_needed` are echoed after defense-in-depth redaction of common absolute paths, `file://` URIs, URL queries/auth, and secret formats. Callers must still sanitize manifest fields and filenames beforehand.

## 4. Unified Status Model & Verdict Rules

### Per-Check Statuses

| Status | Meaning | Counts as Pass Evidence? |
|---|---|---|
| `PASS` | Verified by real execution within current scope | Only for the exact tested capability |
| `FAIL` | Real check failed or target is missing | No |
| `NOT_TESTED` | Not executed, unverifiable, or insufficient evidence | No |
| `NEEDS_APPROVAL` | Check or target action requires explicit human approval | No |

### Verdict Aggregation (Precedence: `BLOCKED` > `NEEDS_ACTION` > `READY`)

| Verdict | Condition | Script Exit Code |
|---|---|---|
| `READY` | All required checks are `PASS` (optional non-PASS items appear in `warnings`) | `0` |
| `BLOCKED` | At least one required check is `FAIL` | `1` |
| `NEEDS_ACTION` | No required `FAIL`, and at least one required check is `NOT_TESTED` or `NEEDS_APPROVAL` | `2` |
| `ERROR` | Invalid manifest, invalid arguments, security rejection, or runtime failure | `3` |

- Never skip a required check or silently downgrade a required check to optional.
- A local script verdict of `READY` covers **only** the local checks in the manifest. If the task also requires host-native tools or functional execution, include `host_native_or_functional` checks (yielding local `NEEDS_ACTION` / exit `2`) and compute the final task-level verdict only after direct observation in the current host session.

## 5. Required Markdown Readiness Report Structure

Every final TaskReady report must include:

1. **Header**: Task ID, Goal, Checked At (timestamp), Environment summary (OS/arch/Python; no private absolute paths or account IDs), and Final Task Verdict (`READY` / `NEEDS_ACTION` / `BLOCKED`).
2. **Checks Table**: Check ID, Required/Optional, Status, Real Action Taken, Brief Observation, Evidence Source (`local_checker` / `host_session` / `user_approval`), Limitation or Failure Reason.
3. **Warnings**: Any optional check failures or non-PASS notes.
4. **Required User Actions**: Exact approval or remediation actions needed (if any).
5. **Decision & Next Step**: Whether the task may proceed and the single explicit next action (stopping before full production if the user only asked for a readiness check).
6. **Sanitization Rule**: Never include raw file contents, secrets, tokens, query parameters, environment variable values, account identifiers, or private absolute home paths.
