#!/usr/bin/env python3
"""TaskReady deterministic local readiness checker (Python 3.9+ stdlib only).

Runs task-scoped, non-destructive local checks strictly inside an explicitly
authorized workspace directory and emits deterministic UTF-8 JSON to stdout.

Security model:
- On POSIX platforms supporting dir_fd + O_NOFOLLOW + O_DIRECTORY (macOS/Linux),
  local workspace traversal and probe I/O are anchored to an opened workspace
  directory file descriptor (dir_fd) with O_NOFOLLOW at every path component to
  mitigate path-component symlink-swap TOCTOU races.
- On platforms without dir_fd/O_NOFOLLOW (e.g., Windows), falls back to
  canonical realpath + commonpath checks (best-effort; not descriptor-pinned).
- User-space checks are not an OS/kernel sandbox and rely on host/OS permissions.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import errno
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import stat
import sys
import tempfile
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple

SCHEMA_VERSION = 1

EXIT_READY = 0
EXIT_BLOCKED = 1
EXIT_NEEDS_ACTION = 2
EXIT_ERROR = 3

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_NOT_TESTED = "NOT_TESTED"
STATUS_NEEDS_APPROVAL = "NEEDS_APPROVAL"

VERDICT_READY = "READY"
VERDICT_BLOCKED = "BLOCKED"
VERDICT_NEEDS_ACTION = "NEEDS_ACTION"
VERDICT_ERROR = "ERROR"

EVIDENCE_LOCAL = "local_checker"
EVIDENCE_HOST_REQUIRED = "host_session_required"

ALLOWED_TOP_LEVEL_KEYS = frozenset({"schema_version", "task_id", "goal", "checks"})
ALLOWED_CHECK_TYPES = frozenset(
    {
        "file_readable",
        "directory_exists",
        "directory_write_probe",
        "command_discoverable",
        "host_native_or_functional",
    }
)

COMMON_CHECK_KEYS = frozenset({"id", "type", "required", "description"})
TYPE_ALLOWED_KEYS = {
    "file_readable": COMMON_CHECK_KEYS | {"path"},
    "directory_exists": COMMON_CHECK_KEYS | {"path"},
    "directory_write_probe": COMMON_CHECK_KEYS | {"path"},
    "command_discoverable": COMMON_CHECK_KEYS | {"command"},
    "host_native_or_functional": COMMON_CHECK_KEYS
    | {"requires_approval", "action_needed"},
}

MAX_MANIFEST_BYTES = 1024 * 1024
MAX_ID_LEN = 128
MAX_TEXT_LEN = 500
MAX_PATH_LEN = 512
MAX_COMMAND_LEN = 128
MAX_SYMLINK_HOPS = 16
READ_SAMPLE_BYTES = 64
WRITE_PROBE_PAYLOAD = b"taskready-write-probe\n"

COMMAND_RE = re.compile(r"^[A-Za-z0-9._+@:-]+$")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
DISALLOWED_ID_CHARS = frozenset("/\\:?&#")

# Privacy redaction patterns (defense-in-depth for free-text manifest fields).
_FILE_URI_RE = re.compile(r"file://[^\s\"'()\[\],;]+", re.IGNORECASE)
_URL_USERINFO_RE = re.compile(r"(https?://)([^/\s@\"']+)@", re.IGNORECASE)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?\"'()\[\]]+)\?[^\s\"'()\[\]]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd|pwd)"
    r"(\s*[:=]\s*)([^\s,;\"'`]+)",
    re.IGNORECASE,
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,})\b"
)
_WIN_ABS_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"'()\[\],;]+|\\\\[A-Za-z0-9._-]+\\[^\s\"'()\[\],;]+)"
)
_POSIX_ABS_PATH_RE = re.compile(
    r"(^|[\s\"'(\[=:])(/(?:(?:[^\s\"'()\[\],;/]+/)+[^\s\"'()\[\],;/]+|"
    r"(?:Users|home|etc|var|tmp|private|root|opt|Volumes)\b(?:/[^\s\"'()\[\],;]*)?))"
)
_TILDE_PATH_RE = re.compile(r"(^|[\s\"'(\[=:])(~/[^\s\"'()\[\],;]+)")

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_SYMLINK_OR_NOTDIR_ERRNOS = frozenset(
    code
    for code in (
        errno.ELOOP,
        errno.ENOTDIR,
        getattr(errno, "EMLINK", None),
    )
    if code is not None
)
_SYMLINK_FILE_ERRNOS = frozenset(
    code
    for code in (
        errno.ELOOP,
        getattr(errno, "EMLINK", None),
    )
    if code is not None
)


SUPPORTS_POSIX_DIR_FD = (
    os.name == "posix"
    and os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.readlink in os.supports_dir_fd
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
)


def _supports_posix_dir_fd() -> bool:
    return SUPPORTS_POSIX_DIR_FD


class TaskReadyError(Exception):
    """Structured error mapped to exit code 3 without leaking sensitive data."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        check_id: Optional[str] = None,
        relative_target: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.check_id = check_id
        self.relative_target = relative_target


class _CheckFailure(Exception):
    """Internal typed check-level failure (mapped to FAIL status, not exit 3)."""

    def __init__(
        self,
        error_code: str,
        observation: str,
        limitation: str,
        action_required: str,
    ) -> None:
        super().__init__(observation)
        self.error_code = error_code
        self.observation = observation
        self.limitation = limitation
        self.action_required = action_required


class _StrictArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises TaskReadyError instead of exiting with code 2."""

    def error(self, message: str) -> NoReturn:
        raise TaskReadyError(
            "INVALID_ARGUMENTS",
            "Invalid CLI arguments; required options are --workspace and --manifest.",
        )


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _environment_summary() -> Dict[str, Any]:
    return {
        "os": platform.system() or "unknown",
        "machine": platform.machine() or "unknown",
        "python_version": platform.python_version(),
        "path_containment_mode": (
            "posix_dir_fd_nofollow"
            if _supports_posix_dir_fd()
            else "realpath_fallback"
        ),
    }


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _sanitize_text_field(value: str) -> Tuple[str, bool]:
    """Redact common absolute paths, URL queries/auth, and secret patterns."""
    original = value
    text = _FILE_URI_RE.sub("[REDACTED_PATH]", value)
    text = _URL_USERINFO_RE.sub(r"\1[REDACTED_AUTH]@", text)
    text = _URL_QUERY_RE.sub(r"\1?[REDACTED_QUERY]", text)
    text = _BEARER_RE.sub(r"\1 [REDACTED_SECRET]", text)
    text = _KV_SECRET_RE.sub(r"\1\2[REDACTED_SECRET]", text)
    text = _KNOWN_TOKEN_RE.sub("[REDACTED_SECRET]", text)
    text = _WIN_ABS_PATH_RE.sub("[REDACTED_PATH]", text)
    text = _POSIX_ABS_PATH_RE.sub(r"\1[REDACTED_PATH]", text)
    text = _TILDE_PATH_RE.sub(r"\1[REDACTED_PATH]", text)
    return text, (text != original)


def _validate_non_empty_str(
    value: Any,
    field_name: str,
    *,
    max_len: int,
    check_id: Optional[str] = None,
) -> str:
    if not isinstance(value, str):
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' must be a string.",
            check_id=check_id,
        )
    if _has_control_chars(value):
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' contains disallowed control characters.",
            check_id=check_id,
        )
    stripped = value.strip()
    if not stripped:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' must be a non-empty string.",
            check_id=check_id,
        )
    if len(stripped) > max_len:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' exceeds maximum length ({max_len}).",
            check_id=check_id,
        )
    return stripped


def _validate_identifier(value: Any, field_name: str) -> str:
    """Validate task_id / check id strictly so paths or secrets cannot be embedded."""
    ident = _validate_non_empty_str(value, field_name, max_len=MAX_ID_LEN)
    if (
        any(ch.isspace() for ch in ident)
        or any(ch in DISALLOWED_ID_CHARS for ch in ident)
        or ident.startswith((".", "~"))
        or WINDOWS_DRIVE_RE.match(ident)
    ):
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' must be a sanitized identifier without paths, "
            "colons, query markers, or whitespace.",
        )
    _, had_sensitive = _sanitize_text_field(ident)
    if had_sensitive:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field '{field_name}' contains a disallowed sensitive token pattern.",
        )
    return ident


def _validate_relative_path(raw_path: Any, check_id: str) -> str:
    if not isinstance(raw_path, str):
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Field 'path' must be a string.",
            check_id=check_id,
        )
    if _has_control_chars(raw_path):
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Path contains disallowed control characters.",
            check_id=check_id,
        )
    if not raw_path or not raw_path.strip():
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Field 'path' must be non-empty.",
            check_id=check_id,
        )
    if len(raw_path) > MAX_PATH_LEN:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Field 'path' exceeds maximum length ({MAX_PATH_LEN}).",
            check_id=check_id,
        )
    if "\\" in raw_path:
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Backslashes are not allowed in relative paths; use forward slashes.",
            check_id=check_id,
        )
    if raw_path.startswith("/") or os.path.isabs(raw_path) or WINDOWS_DRIVE_RE.match(raw_path):
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Absolute paths are rejected; path must be relative to workspace.",
            check_id=check_id,
        )
    if raw_path.startswith("~/") or raw_path == "~":
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Home-relative tilde paths are rejected; path must be relative to workspace.",
            check_id=check_id,
        )
    segments = raw_path.split("/")
    if any(seg == ".." for seg in segments):
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Parent directory traversal ('..') is rejected.",
            check_id=check_id,
        )
    return raw_path


def _validate_command_name(raw_command: Any, check_id: str) -> str:
    if not isinstance(raw_command, str):
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Field 'command' must be a string.",
            check_id=check_id,
        )
    if _has_control_chars(raw_command):
        raise TaskReadyError(
            "COMMAND_SECURITY_VIOLATION",
            "Command name contains disallowed control characters.",
            check_id=check_id,
        )
    if not raw_command or len(raw_command) > MAX_COMMAND_LEN:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Command name must be between 1 and {MAX_COMMAND_LEN} characters.",
            check_id=check_id,
        )
    if (
        raw_command in {".", ".."}
        or raw_command.startswith("-")
        or "/" in raw_command
        or "\\" in raw_command
        or not COMMAND_RE.match(raw_command)
    ):
        raise TaskReadyError(
            "COMMAND_SECURITY_VIOLATION",
            "Invalid executable name; paths, whitespace, flags, and shell metacharacters are rejected.",
            check_id=check_id,
        )
    return raw_command


def validate_manifest(data: Any) -> Dict[str, Any]:
    """Validate manifest structure and return normalized, sanitized manifest dictionary."""
    if not isinstance(data, dict):
        raise TaskReadyError("INVALID_MANIFEST", "Manifest root must be a JSON object.")

    unknown_top = sorted(set(data.keys()) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown_top:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Unknown top-level manifest field(s).",
        )

    missing_top = sorted(ALLOWED_TOP_LEVEL_KEYS - set(data.keys()))
    if missing_top:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Missing required top-level manifest field(s): {', '.join(missing_top)}.",
        )

    schema_version = data["schema_version"]
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise TaskReadyError(
            "INVALID_MANIFEST", "Field 'schema_version' must be integer 1."
        )
    if schema_version != SCHEMA_VERSION:
        raise TaskReadyError(
            "UNSUPPORTED_SCHEMA",
            f"Unsupported schema_version '{schema_version}'; expected {SCHEMA_VERSION}.",
        )

    task_id = _validate_identifier(data["task_id"], "task_id")
    raw_goal = _validate_non_empty_str(data["goal"], "goal", max_len=MAX_TEXT_LEN)
    sanitization_warnings: List[str] = []
    goal, goal_redacted = _sanitize_text_field(raw_goal)
    if goal_redacted:
        sanitization_warnings.append(
            "Redacted path, query, or secret-like pattern from manifest field 'goal'; "
            "callers should sanitize manifest text before invoking TaskReady."
        )

    raw_checks = data["checks"]
    if not isinstance(raw_checks, list) or not raw_checks:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Field 'checks' must be a non-empty array; empty manifests cannot be READY.",
        )

    seen_ids = set()
    normalized_checks: List[Dict[str, Any]] = []
    required_count = 0

    for idx, item in enumerate(raw_checks):
        if not isinstance(item, dict):
            raise TaskReadyError(
                "INVALID_MANIFEST", f"Check at index {idx} must be a JSON object."
            )

        if "id" not in item:
            raise TaskReadyError(
                "INVALID_MANIFEST", f"Check at index {idx} is missing required field 'id'."
            )
        check_id = _validate_identifier(item["id"], "id")
        if check_id in seen_ids:
            raise TaskReadyError(
                "INVALID_MANIFEST",
                f"Duplicate check id '{check_id}'.",
                check_id=check_id,
            )
        seen_ids.add(check_id)

        check_type = item.get("type")
        if not isinstance(check_type, str) or check_type not in ALLOWED_CHECK_TYPES:
            raise TaskReadyError(
                "INVALID_MANIFEST",
                f"Unknown or invalid check type for check '{check_id}'.",
                check_id=check_id,
            )

        allowed_keys = TYPE_ALLOWED_KEYS[check_type]
        unknown_keys = sorted(set(item.keys()) - allowed_keys)
        if unknown_keys:
            raise TaskReadyError(
                "INVALID_MANIFEST",
                "Unknown field(s) on check.",
                check_id=check_id,
            )

        if "required" not in item or not isinstance(item["required"], bool):
            raise TaskReadyError(
                "INVALID_MANIFEST",
                f"Field 'required' on check '{check_id}' must be a boolean.",
                check_id=check_id,
            )
        is_required = item["required"]
        if is_required:
            required_count += 1

        normalized: Dict[str, Any] = {
            "id": check_id,
            "type": check_type,
            "required": is_required,
        }

        if "description" in item:
            raw_desc = _validate_non_empty_str(
                item["description"],
                "description",
                max_len=MAX_TEXT_LEN,
                check_id=check_id,
            )
            desc, desc_redacted = _sanitize_text_field(raw_desc)
            if desc_redacted:
                sanitization_warnings.append(
                    f"Redacted path, query, or secret-like pattern from check '{check_id}' "
                    "field 'description'; callers should sanitize manifests beforehand."
                )
            normalized["description"] = desc

        if check_type in {"file_readable", "directory_exists", "directory_write_probe"}:
            if "path" not in item:
                raise TaskReadyError(
                    "INVALID_MANIFEST",
                    f"Check '{check_id}' of type '{check_type}' requires field 'path'.",
                    check_id=check_id,
                )
            normalized["path"] = _validate_relative_path(item["path"], check_id)

        elif check_type == "command_discoverable":
            if "command" not in item:
                raise TaskReadyError(
                    "INVALID_MANIFEST",
                    f"Check '{check_id}' of type 'command_discoverable' requires field 'command'.",
                    check_id=check_id,
                )
            normalized["command"] = _validate_command_name(item["command"], check_id)

        elif check_type == "host_native_or_functional":
            if "description" not in normalized:
                raise TaskReadyError(
                    "INVALID_MANIFEST",
                    f"Check '{check_id}' of type 'host_native_or_functional' requires field 'description'.",
                    check_id=check_id,
                )
            requires_approval = item.get("requires_approval", False)
            if not isinstance(requires_approval, bool):
                raise TaskReadyError(
                    "INVALID_MANIFEST",
                    f"Field 'requires_approval' on check '{check_id}' must be a boolean.",
                    check_id=check_id,
                )
            normalized["requires_approval"] = requires_approval
            if "action_needed" in item:
                raw_action = _validate_non_empty_str(
                    item["action_needed"],
                    "action_needed",
                    max_len=MAX_TEXT_LEN,
                    check_id=check_id,
                )
                act, act_redacted = _sanitize_text_field(raw_action)
                if act_redacted:
                    sanitization_warnings.append(
                        f"Redacted path, query, or secret-like pattern from check '{check_id}' "
                        "field 'action_needed'; callers should sanitize manifests beforehand."
                    )
                normalized["action_needed"] = act

        normalized_checks.append(normalized)

    if required_count == 0:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            "Manifest must define at least one check with 'required': true.",
        )

    return {
        "schema_version": schema_version,
        "task_id": task_id,
        "goal": goal,
        "checks": normalized_checks,
        "_sanitization_warnings": sanitization_warnings,
    }


def _is_within_workspace(candidate: Path, workspace_root: Path) -> bool:
    try:
        return os.path.commonpath([str(workspace_root), str(candidate)]) == str(
            workspace_root
        )
    except ValueError:
        return False


def _sanitize_os_error(exc: OSError) -> str:
    err_name = errno.errorcode.get(exc.errno, "OSError") if exc.errno else "OSError"
    return f"{exc.__class__.__name__} ({err_name})"


def _close_fds(fds: List[int]) -> None:
    while fds:
        fd = fds.pop()
        try:
            os.close(fd)
        except OSError:
            pass


def _posix_open_in_workspace(
    ws_fd: int,
    workspace_real: Path,
    workspace_abs: Path,
    rel_path: str,
    check_id: str,
    *,
    want_dir: bool,
) -> int:
    """Open target file or directory pinned to ws_fd using O_NOFOLLOW per component.

    Never lets the OS follow a symlink implicitly. In-workspace symlinks are read
    via readlinkat and re-walked strictly inside ws_fd; any symlink escaping
    workspace raises PATH_SECURITY_VIOLATION (exit 3) without out-of-workspace I/O.
    """
    queue = [seg for seg in rel_path.split("/") if seg and seg != "."]
    fd_stack: List[int] = []
    symlink_hops = 0

    def _expand_symlink(seg_name: str, parent_fd: int) -> Optional[int]:
        nonlocal queue, symlink_hops
        symlink_hops += 1
        if symlink_hops > MAX_SYMLINK_HOPS:
            raise _CheckFailure(
                "SYMLINK_LOOP",
                "Too many levels of symbolic links inside workspace.",
                "Symbolic link indirection exceeded safety limit.",
                f"Inspect symbolic links along '{rel_path}'.",
            )
        link_target = os.readlink(seg_name, dir_fd=parent_fd)
        if not link_target or _has_control_chars(link_target) or "\\" in link_target:
            raise TaskReadyError(
                "PATH_SECURITY_VIOLATION",
                "Symlink target contains disallowed characters.",
                check_id=check_id,
            )
        if (
            os.path.isabs(link_target)
            or link_target.startswith("/")
            or WINDOWS_DRIVE_RE.match(link_target)
        ):
            norm_target = Path(os.path.normpath(link_target))
            if _is_within_workspace(norm_target, workspace_real):
                matched_root = workspace_real
            elif _is_within_workspace(norm_target, workspace_abs):
                matched_root = workspace_abs
            else:
                raise TaskReadyError(
                    "PATH_SECURITY_VIOLATION",
                    "Symlink resolves outside the authorized workspace.",
                    check_id=check_id,
                )
            rel_from_root = os.path.relpath(str(norm_target), str(matched_root))
            _close_fds(fd_stack)
            new_parts = (
                []
                if rel_from_root == "."
                else [p for p in rel_from_root.split("/") if p and p != "."]
            )
            queue = new_parts + queue
            if not queue:
                if want_dir:
                    return os.dup(ws_fd)
                raise _CheckFailure(
                    "NOT_REGULAR_FILE",
                    "Target path is a directory, not a regular file.",
                    "Only regular files are accepted by file_readable.",
                    f"Point '{check_id}' to a regular file inside the workspace.",
                )
            return None

        new_parts = [p for p in link_target.split("/") if p and p != "."]
        queue = new_parts + queue
        if not queue:
            if want_dir:
                return os.dup(fd_stack[-1] if fd_stack else ws_fd)
            raise _CheckFailure(
                "NOT_REGULAR_FILE",
                "Target path is a directory, not a regular file.",
                "Only regular files are accepted by file_readable.",
                f"Point '{check_id}' to a regular file inside the workspace.",
            )
        return None

    try:
        if not queue:
            if want_dir:
                return os.dup(ws_fd)
            raise _CheckFailure(
                "NOT_REGULAR_FILE",
                "Target path is a directory, not a regular file.",
                "Only regular files are accepted by file_readable.",
                f"Point '{check_id}' to a regular file inside the workspace.",
            )

        while queue:
            seg = queue.pop(0)
            if not seg or seg == ".":
                continue
            if seg == "..":
                if not fd_stack:
                    raise TaskReadyError(
                        "PATH_SECURITY_VIOLATION",
                        "Symlink resolves outside the authorized workspace.",
                        check_id=check_id,
                    )
                os.close(fd_stack.pop())
                if not queue:
                    if want_dir:
                        return os.dup(fd_stack[-1] if fd_stack else ws_fd)
                    raise _CheckFailure(
                        "NOT_REGULAR_FILE",
                        "Target path is a directory, not a regular file.",
                        "Only regular files are accepted by file_readable.",
                        f"Point '{check_id}' to a regular file inside the workspace.",
                    )
                continue

            cur_fd = fd_stack[-1] if fd_stack else ws_fd
            is_last = len(queue) == 0

            if not is_last or want_dir:
                try:
                    next_fd = os.open(
                        seg,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC,
                        dir_fd=cur_fd,
                    )
                except FileNotFoundError:
                    if want_dir:
                        raise _CheckFailure(
                            "DIRECTORY_NOT_FOUND",
                            "Target directory does not exist (not auto-created).",
                            "TaskReady never creates unauthorized or missing directories.",
                            f"Create or authorize directory '{rel_path}' inside the workspace.",
                        )
                    raise _CheckFailure(
                        "FILE_NOT_FOUND",
                        "Target file does not exist.",
                        "File was missing at check time.",
                        f"Provide the required file at '{rel_path}' inside the workspace.",
                    )
                except PermissionError as exc:
                    try:
                        lst = os.stat(seg, dir_fd=cur_fd, follow_symlinks=False)
                        if stat.S_ISLNK(lst.st_mode):
                            early_fd = _expand_symlink(seg, cur_fd)
                            if early_fd is not None:
                                return early_fd
                            continue
                    except OSError:
                        pass
                    if want_dir:
                        raise _CheckFailure(
                            "DIRECTORY_STAT_FAILED",
                            f"Cannot inspect target directory: {_sanitize_os_error(exc)}.",
                            "Target directory could not be inspected.",
                            f"Verify permissions on '{rel_path}'.",
                        )
                    raise _CheckFailure(
                        "PERMISSION_DENIED",
                        f"Cannot traverse path to target file: {_sanitize_os_error(exc)}.",
                        "Access denied by OS or host permissions.",
                        f"Grant read/traverse access to '{rel_path}' or select an authorized file.",
                    )
                except OSError as exc:
                    if exc.errno in _SYMLINK_OR_NOTDIR_ERRNOS:
                        try:
                            lst = os.stat(seg, dir_fd=cur_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            raise _CheckFailure(
                                "DIRECTORY_NOT_FOUND" if want_dir else "FILE_NOT_FOUND",
                                "Target path disappeared during check.",
                                "Path changed concurrently during verification.",
                                f"Re-run check when '{rel_path}' is stable.",
                            )
                        except OSError as stat_exc:
                            raise _CheckFailure(
                                "DIRECTORY_STAT_FAILED" if want_dir else "FILE_STAT_FAILED",
                                f"Failed to inspect path component: {_sanitize_os_error(stat_exc)}.",
                                "Path component could not be inspected.",
                                f"Verify path '{rel_path}' inside the workspace.",
                            )
                        if stat.S_ISLNK(lst.st_mode):
                            early_fd = _expand_symlink(seg, cur_fd)
                            if early_fd is not None:
                                return early_fd
                            continue
                        if is_last and want_dir:
                            raise _CheckFailure(
                                "NOT_A_DIRECTORY",
                                "Target path exists but is not a directory.",
                                "Target must be an existing directory.",
                                f"Point '{check_id}' to an existing directory.",
                            )
                        raise _CheckFailure(
                            "DIRECTORY_NOT_FOUND" if want_dir else "FILE_NOT_FOUND",
                            "Intermediate path component is not a directory.",
                            "Parent path component is not a directory.",
                            f"Verify parent directories for '{rel_path}'.",
                        )
                    raise _CheckFailure(
                        "DIRECTORY_STAT_FAILED" if want_dir else "FILE_STAT_FAILED",
                        f"Failed to open directory component: {_sanitize_os_error(exc)}.",
                        "Target path could not be opened.",
                        f"Inspect target path '{rel_path}' inside the workspace.",
                    )

                if is_last:
                    return next_fd
                fd_stack.append(next_fd)
                continue

            # Final component for file_readable (want_dir is False)
            try:
                file_fd = os.open(
                    seg,
                    os.O_RDONLY | os.O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC,
                    dir_fd=cur_fd,
                )
            except FileNotFoundError:
                raise _CheckFailure(
                    "FILE_NOT_FOUND",
                    "Target file does not exist.",
                    "File was missing at check time.",
                    f"Provide the required file at '{rel_path}' inside the workspace.",
                )
            except PermissionError as exc:
                try:
                    lst = os.stat(seg, dir_fd=cur_fd, follow_symlinks=False)
                except OSError:
                    raise _CheckFailure(
                        "PERMISSION_DENIED",
                        f"Cannot inspect target file: {_sanitize_os_error(exc)}.",
                        "Access denied by OS or host permissions.",
                        f"Grant read access to '{rel_path}' or select an authorized file.",
                    )
                if stat.S_ISLNK(lst.st_mode):
                    early_fd = _expand_symlink(seg, cur_fd)
                    if early_fd is not None:
                        return early_fd
                    continue
                if not stat.S_ISREG(lst.st_mode):
                    kind = "directory" if stat.S_ISDIR(lst.st_mode) else "non-regular file"
                    raise _CheckFailure(
                        "NOT_REGULAR_FILE",
                        f"Target path is a {kind}, not a regular file.",
                        "Only regular files are accepted by file_readable.",
                        f"Point '{check_id}' to a regular file inside the workspace.",
                    )
                raise _CheckFailure(
                    "FILE_NOT_READABLE",
                    f"File exists but cannot be opened/read: {_sanitize_os_error(exc)}.",
                    "Path existence does not guarantee readability.",
                    f"Ensure read permission on '{rel_path}' in the authorized workspace.",
                )
            except OSError as exc:
                if exc.errno in _SYMLINK_FILE_ERRNOS:
                    try:
                        lst = os.stat(seg, dir_fd=cur_fd, follow_symlinks=False)
                        if stat.S_ISLNK(lst.st_mode):
                            early_fd = _expand_symlink(seg, cur_fd)
                            if early_fd is not None:
                                return early_fd
                            continue
                    except OSError:
                        pass
                raise _CheckFailure(
                    "FILE_NOT_READABLE",
                    f"Failed to open file: {_sanitize_os_error(exc)}.",
                    "Actual file open failed.",
                    f"Check file readability for '{rel_path}'.",
                )

            try:
                fst = os.fstat(file_fd)
            except OSError as exc:
                os.close(file_fd)
                raise _CheckFailure(
                    "FILE_STAT_FAILED",
                    f"Failed to inspect opened file: {_sanitize_os_error(exc)}.",
                    "Opened file could not be verified.",
                    f"Inspect target path '{rel_path}' inside the workspace.",
                )

            if not stat.S_ISREG(fst.st_mode):
                os.close(file_fd)
                kind = "directory" if stat.S_ISDIR(fst.st_mode) else "non-regular file"
                raise _CheckFailure(
                    "NOT_REGULAR_FILE",
                    f"Target path is a {kind}, not a regular file.",
                    "Only regular files are accepted by file_readable.",
                    f"Point '{check_id}' to a regular file inside the workspace.",
                )
            return file_fd

        raise _CheckFailure(  # pragma: no cover - defensive fallback
            "FILE_NOT_FOUND" if not want_dir else "DIRECTORY_NOT_FOUND",
            "Target path could not be resolved.",
            "Target path was empty after resolution.",
            f"Verify path '{rel_path}' inside the workspace.",
        )
    finally:
        _close_fds(fd_stack)


def _resolve_workspace_target_fallback(
    workspace_real: Path, rel_path: str, check_id: str
) -> Path:
    """Fallback canonical path containment for platforms without dir_fd/O_NOFOLLOW."""
    parts = [segment for segment in rel_path.split("/") if segment and segment != "."]
    current = workspace_real
    for part in parts:
        current = current / part
        if os.path.islink(current):
            resolved_link = Path(os.path.realpath(current))
            if not _is_within_workspace(resolved_link, workspace_real):
                raise TaskReadyError(
                    "PATH_SECURITY_VIOLATION",
                    "Symlink resolves outside the authorized workspace.",
                    check_id=check_id,
                )
    final_resolved = Path(os.path.realpath(current))
    if not _is_within_workspace(final_resolved, workspace_real):
        raise TaskReadyError(
            "PATH_SECURITY_VIOLATION",
            "Resolved path escapes the authorized workspace.",
            check_id=check_id,
        )
    return final_resolved


def _fail_result(
    check: Dict[str, Any], target: str, action: str, failure: _CheckFailure
) -> Dict[str, Any]:
    return {
        "id": check["id"],
        "type": check["type"],
        "required": check["required"],
        "target": target,
        "status": STATUS_FAIL,
        "action": action,
        "observation": failure.observation,
        "evidence_source": EVIDENCE_LOCAL,
        "error_code": failure.error_code,
        "limitation": failure.limitation,
        "action_required": failure.action_required,
    }


def _run_file_readable(
    ws_fd: Optional[int],
    workspace_real: Path,
    workspace_abs: Path,
    check: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    check_id = check["id"]
    rel_path = check["path"]
    action = (
        f"Verify regular file '{rel_path}' exists within workspace and sample up to "
        f"{READ_SAMPLE_BYTES} bytes without outputting file contents."
    )

    if ws_fd is not None:
        try:
            file_fd = _posix_open_in_workspace(
                ws_fd, workspace_real, workspace_abs, rel_path, check_id, want_dir=False
            )
        except _CheckFailure as failure:
            return _fail_result(check, rel_path, action, failure), []
        try:
            sample = os.read(file_fd, READ_SAMPLE_BYTES)
            sampled_len = len(sample)
        except PermissionError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "FILE_NOT_READABLE",
                        f"File exists but cannot be read: {_sanitize_os_error(exc)}.",
                        "Path existence does not guarantee readability.",
                        f"Ensure read permission on '{rel_path}' in the authorized workspace.",
                    ),
                ),
                [],
            )
        except OSError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "FILE_NOT_READABLE",
                        f"Failed to read file: {_sanitize_os_error(exc)}.",
                        "Actual file read failed.",
                        f"Check file readability for '{rel_path}'.",
                    ),
                ),
                [],
            )
        finally:
            os.close(file_fd)
    else:
        resolved = _resolve_workspace_target_fallback(workspace_real, rel_path, check_id)
        try:
            st = os.stat(str(resolved))
        except FileNotFoundError:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "FILE_NOT_FOUND",
                        "Target file does not exist.",
                        "File was missing at check time.",
                        f"Provide the required file at '{rel_path}' inside the workspace.",
                    ),
                ),
                [],
            )
        except OSError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "FILE_STAT_FAILED",
                        f"Failed to inspect target file: {_sanitize_os_error(exc)}.",
                        "Target file could not be inspected.",
                        f"Inspect target path '{rel_path}' inside the workspace.",
                    ),
                ),
                [],
            )
        if not stat.S_ISREG(st.st_mode):
            kind = "directory" if stat.S_ISDIR(st.st_mode) else "non-regular file"
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "NOT_REGULAR_FILE",
                        f"Target path is a {kind}, not a regular file.",
                        "Only regular files are accepted by file_readable.",
                        f"Point '{check_id}' to a regular file inside the workspace.",
                    ),
                ),
                [],
            )
        try:
            fd = os.open(str(resolved), os.O_RDONLY | _O_NONBLOCK)
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode):
                    return (
                        _fail_result(
                            check,
                            rel_path,
                            action,
                            _CheckFailure(
                                "NOT_REGULAR_FILE",
                                "Opened target is not a regular file.",
                                "Only regular files are accepted by file_readable.",
                                f"Point '{check_id}' to a regular file inside the workspace.",
                            ),
                        ),
                        [],
                    )
                sampled_len = len(os.read(fd, READ_SAMPLE_BYTES))
            finally:
                os.close(fd)
        except OSError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "FILE_NOT_READABLE",
                        f"File exists but cannot be opened/read: {_sanitize_os_error(exc)}.",
                        "Path existence does not guarantee readability.",
                        f"Ensure read permission on '{rel_path}' in the authorized workspace.",
                    ),
                ),
                [],
            )

    return (
        {
            "id": check_id,
            "type": check["type"],
            "required": check["required"],
            "target": rel_path,
            "status": STATUS_PASS,
            "action": action,
            "observation": f"Regular file opened and read ({sampled_len} bytes sampled; content omitted).",
            "evidence_source": EVIDENCE_LOCAL,
            "error_code": None,
            "limitation": "Verifies readability at check time only; does not validate file content semantics.",
            "action_required": None,
        },
        [],
    )


def _run_directory_exists(
    ws_fd: Optional[int],
    workspace_real: Path,
    workspace_abs: Path,
    check: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    check_id = check["id"]
    rel_path = check["path"]
    action = f"Verify directory '{rel_path}' exists within workspace (without testing write access)."

    if ws_fd is not None:
        try:
            dir_fd = _posix_open_in_workspace(
                ws_fd, workspace_real, workspace_abs, rel_path, check_id, want_dir=True
            )
        except _CheckFailure as failure:
            return _fail_result(check, rel_path, action, failure), []
        os.close(dir_fd)
    else:
        resolved = _resolve_workspace_target_fallback(workspace_real, rel_path, check_id)
        try:
            st = os.stat(str(resolved))
        except FileNotFoundError:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "DIRECTORY_NOT_FOUND",
                        "Target directory does not exist.",
                        "Missing directories are not auto-created.",
                        f"Create or authorize directory '{rel_path}' inside the workspace.",
                    ),
                ),
                [],
            )
        except OSError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "DIRECTORY_STAT_FAILED",
                        f"Failed to inspect directory: {_sanitize_os_error(exc)}.",
                        "Directory could not be verified.",
                        f"Verify permissions on '{rel_path}'.",
                    ),
                ),
                [],
            )
        if not stat.S_ISDIR(st.st_mode):
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "NOT_A_DIRECTORY",
                        "Target path exists but is not a directory.",
                        "Target must be an existing directory.",
                        f"Point '{check_id}' to an existing directory.",
                    ),
                ),
                [],
            )

    return (
        {
            "id": check_id,
            "type": check["type"],
            "required": check["required"],
            "target": rel_path,
            "status": STATUS_PASS,
            "action": action,
            "observation": "Target directory exists (write permission not tested by this check).",
            "evidence_source": EVIDENCE_LOCAL,
            "error_code": None,
            "limitation": "Directory existence does not prove write permission.",
            "action_required": None,
        },
        [],
    )


def _probe_directory_fd_posix(
    target_dir_fd: int, check_id: str, rel_path: str
) -> Tuple[Optional[Tuple[str, str]], Optional[str], Optional[str], List[str]]:
    """Create, verify, and unlink a unique temporary probe pinned to target_dir_fd."""
    probe_name: Optional[str] = None
    created = False
    warnings: List[str] = []
    write_error: Optional[Tuple[str, str]] = None

    try:
        fd: Optional[int] = None
        for _ in range(16):
            candidate = f".taskready-probe-{secrets.token_hex(8)}.tmp"
            try:
                fd = os.open(
                    candidate,
                    os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW | _O_CLOEXEC,
                    0o600,
                    dir_fd=target_dir_fd,
                )
                probe_name = candidate
                created = True
                break
            except FileExistsError:
                continue
        if fd is None or probe_name is None:
            write_error = (
                "DIRECTORY_NOT_WRITABLE",
                "Could not allocate a unique temporary probe filename.",
            )
        else:
            try:
                written = os.write(fd, WRITE_PROBE_PAYLOAD)
            finally:
                os.close(fd)
            if written != len(WRITE_PROBE_PAYLOAD):
                write_error = (
                    "WRITE_INCOMPLETE",
                    "Temporary probe file write was incomplete.",
                )
            else:
                rfd = os.open(
                    probe_name,
                    os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC,
                    dir_fd=target_dir_fd,
                )
                try:
                    fst = os.fstat(rfd)
                    if not stat.S_ISREG(fst.st_mode):
                        write_error = (
                            "WRITE_VERIFY_MISMATCH",
                            "Temporary probe target is no longer a regular file.",
                        )
                    else:
                        read_back = os.read(rfd, len(WRITE_PROBE_PAYLOAD) + 1)
                        if read_back != WRITE_PROBE_PAYLOAD:
                            write_error = (
                                "WRITE_VERIFY_MISMATCH",
                                "Temporary probe file read-back did not match written test bytes.",
                            )
                finally:
                    os.close(rfd)
    except PermissionError as exc:
        write_error = (
            "DIRECTORY_NOT_WRITABLE",
            f"Directory write probe failed: {_sanitize_os_error(exc)}.",
        )
    except OSError as exc:
        write_error = (
            "DIRECTORY_NOT_WRITABLE",
            f"Directory write probe failed: {_sanitize_os_error(exc)}.",
        )

    cleanup_error: Optional[str] = None
    if created and probe_name is not None:
        try:
            os.unlink(probe_name, dir_fd=target_dir_fd)
        except OSError as exc:
            cleanup_error = _sanitize_os_error(exc)
            warnings.append(
                f"Check '{check_id}' left temporary probe file '{rel_path}/{probe_name}' "
                f"because cleanup failed ({cleanup_error})."
            )

    return write_error, cleanup_error, probe_name, warnings


def _run_directory_write_probe(
    ws_fd: Optional[int],
    workspace_real: Path,
    workspace_abs: Path,
    check: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    check_id = check["id"]
    rel_path = check["path"]
    action = (
        f"Verify directory '{rel_path}' exists, atomically create a unique temporary "
        "probe file, write/read synthetic bytes, and delete only the created probe file."
    )

    if ws_fd is not None:
        try:
            target_dir_fd = _posix_open_in_workspace(
                ws_fd, workspace_real, workspace_abs, rel_path, check_id, want_dir=True
            )
        except _CheckFailure as failure:
            return _fail_result(check, rel_path, action, failure), []
        try:
            write_error, cleanup_error, probe_name, warnings = _probe_directory_fd_posix(
                target_dir_fd, check_id, rel_path
            )
        finally:
            os.close(target_dir_fd)
    else:
        resolved = _resolve_workspace_target_fallback(workspace_real, rel_path, check_id)
        try:
            st = os.stat(str(resolved))
        except FileNotFoundError:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "DIRECTORY_NOT_FOUND",
                        "Target directory does not exist (not auto-created).",
                        "TaskReady never creates unauthorized or missing directories.",
                        f"Create and authorize directory '{rel_path}' before retrying.",
                    ),
                ),
                [],
            )
        except OSError as exc:
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "DIRECTORY_STAT_FAILED",
                        f"Cannot inspect target directory: {_sanitize_os_error(exc)}.",
                        "Target directory could not be inspected.",
                        f"Verify directory access for '{rel_path}'.",
                    ),
                ),
                [],
            )
        if not stat.S_ISDIR(st.st_mode):
            return (
                _fail_result(
                    check,
                    rel_path,
                    action,
                    _CheckFailure(
                        "NOT_A_DIRECTORY",
                        "Target path exists but is not a directory.",
                        "Write probe requires an existing directory.",
                        f"Specify an existing directory path for '{check_id}'.",
                    ),
                ),
                [],
            )

        probe_path: Optional[str] = None
        probe_name = None
        warnings = []
        write_error = None
        try:
            fd, probe_path = tempfile.mkstemp(
                prefix=".taskready-probe-",
                suffix=".tmp",
                dir=str(resolved),
            )
            probe_name = os.path.basename(probe_path)
            try:
                written = os.write(fd, WRITE_PROBE_PAYLOAD)
            finally:
                os.close(fd)
            if written != len(WRITE_PROBE_PAYLOAD):
                write_error = (
                    "WRITE_INCOMPLETE",
                    "Temporary probe file write was incomplete.",
                )
            else:
                with open(probe_path, "rb") as handle:
                    read_back = handle.read(len(WRITE_PROBE_PAYLOAD) + 1)
                if read_back != WRITE_PROBE_PAYLOAD:
                    write_error = (
                        "WRITE_VERIFY_MISMATCH",
                        "Temporary probe file read-back did not match written test bytes.",
                    )
        except OSError as exc:
            write_error = (
                "DIRECTORY_NOT_WRITABLE",
                f"Directory write probe failed: {_sanitize_os_error(exc)}.",
            )
        cleanup_error = None
        if probe_path is not None:
            try:
                os.unlink(probe_path)
            except OSError as exc:
                cleanup_error = _sanitize_os_error(exc)
                warnings.append(
                    f"Check '{check_id}' left temporary probe file '{rel_path}/{probe_name}' "
                    f"because cleanup failed ({cleanup_error})."
                )

    if write_error is not None:
        err_code, obs = write_error
        if cleanup_error is not None:
            obs = f"{obs} Cleanup of temporary probe '{probe_name}' also failed ({cleanup_error})."
            err_code = "WRITE_AND_CLEANUP_FAILED"
        return (
            {
                "id": check_id,
                "type": check["type"],
                "required": check["required"],
                "target": rel_path,
                "status": STATUS_FAIL,
                "action": action,
                "observation": obs,
                "evidence_source": EVIDENCE_LOCAL,
                "error_code": err_code,
                "limitation": "Directory is not writable under current permissions.",
                "action_required": f"Grant write access to '{rel_path}' or choose an authorized writable directory.",
            },
            warnings,
        )

    if cleanup_error is not None:
        return (
            {
                "id": check_id,
                "type": check["type"],
                "required": check["required"],
                "target": rel_path,
                "status": STATUS_FAIL,
                "action": action,
                "observation": (
                    f"Temporary write/read probe succeeded, but cleanup of '{probe_name}' "
                    f"failed ({cleanup_error})."
                ),
                "evidence_source": EVIDENCE_LOCAL,
                "error_code": "CLEANUP_FAILED",
                "limitation": "Probe file cleanup must succeed to leave workspace clean.",
                "action_required": f"Remove leftover probe file '{rel_path}/{probe_name}' and verify delete permissions.",
            },
            warnings,
        )

    return (
        {
            "id": check_id,
            "type": check["type"],
            "required": check["required"],
            "target": rel_path,
            "status": STATUS_PASS,
            "action": action,
            "observation": "Unique temporary probe file created, verified, and removed cleanly without touching existing files.",
            "evidence_source": EVIDENCE_LOCAL,
            "error_code": None,
            "limitation": "Proves small-file write/delete at check time only; does not guarantee disk capacity or OS-level isolation against same-user concurrent renames.",
            "action_required": None,
        },
        warnings,
    )


def _run_command_discoverable(
    check: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    check_id = check["id"]
    command = check["command"]
    action = f"Check whether executable '{command}' is discoverable on PATH via shutil.which (no execution)."

    located = shutil.which(command)
    if located is None:
        return (
            {
                "id": check_id,
                "type": check["type"],
                "required": check["required"],
                "target": command,
                "status": STATUS_FAIL,
                "action": action,
                "observation": f"Executable '{command}' was not found on PATH (not installed automatically).",
                "evidence_source": EVIDENCE_LOCAL,
                "error_code": "COMMAND_NOT_FOUND",
                "limitation": "TaskReady does not auto-install missing dependencies.",
                "action_required": f"Install or expose '{command}' on PATH, or choose an alternative workflow.",
            },
            [],
        )

    return (
        {
            "id": check_id,
            "type": check["type"],
            "required": check["required"],
            "target": command,
            "status": STATUS_PASS,
            "action": action,
            "observation": f"Executable '{command}' is discoverable on PATH (command discovery only; functionality not tested).",
            "evidence_source": EVIDENCE_LOCAL,
            "error_code": None,
            "limitation": "Command discovery does not prove task execution, codecs, flags, or permissions work.",
            "action_required": None,
        },
        [],
    )


def _run_host_native_or_functional(
    check: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    check_id = check["id"]
    description = check["description"]
    requires_approval = check.get("requires_approval", False)

    if requires_approval:
        status = STATUS_NEEDS_APPROVAL
        action_required = check.get(
            "action_needed",
            "Obtain explicit user approval before running the minimal authorized check or target action in the host session.",
        )
        observation = (
            "Requires explicit user approval and direct observation in the current host session; "
            "not verified by the local Python checker."
        )
    else:
        status = STATUS_NOT_TESTED
        action_required = check.get(
            "action_needed",
            "Run a task-specific, authorized minimal smoke probe in the current host session and record direct observation.",
        )
        observation = (
            "Not executed by the local Python checker; requires direct verification in the active host session."
        )

    return (
        {
            "id": check_id,
            "type": check["type"],
            "required": check["required"],
            "target": description,
            "status": status,
            "action": "Deferred to active host session (local checker cannot inspect host tools or approvals).",
            "observation": observation,
            "evidence_source": EVIDENCE_HOST_REQUIRED,
            "error_code": None,
            "limitation": "Local checker cannot verify host-native tools, session authorizations, or functional execution.",
            "action_required": action_required,
        },
        [],
    )


def evaluate_manifest(workspace_path: Path, manifest: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """Run all checks in a validated manifest inside workspace_path."""
    if not workspace_path.exists() or not workspace_path.is_dir():
        raise TaskReadyError(
            "INVALID_WORKSPACE",
            "Authorized workspace path must exist and be a directory.",
        )
    workspace_abs = Path(os.path.abspath(workspace_path))
    workspace_real = Path(os.path.realpath(workspace_path))

    ws_fd: Optional[int] = None
    if _supports_posix_dir_fd():
        try:
            ws_fd = os.open(
                str(workspace_real),
                os.O_RDONLY | os.O_DIRECTORY | _O_CLOEXEC,
            )
        except OSError as exc:
            raise TaskReadyError(
                "INVALID_WORKSPACE",
                f"Cannot open authorized workspace directory: {_sanitize_os_error(exc)}.",
            )

    results: List[Dict[str, Any]] = []
    warnings: List[str] = list(manifest.get("_sanitization_warnings", []))

    try:
        for check in manifest["checks"]:
            check_type = check["type"]
            if check_type == "file_readable":
                result, item_warnings = _run_file_readable(
                    ws_fd, workspace_real, workspace_abs, check
                )
            elif check_type == "directory_exists":
                result, item_warnings = _run_directory_exists(
                    ws_fd, workspace_real, workspace_abs, check
                )
            elif check_type == "directory_write_probe":
                result, item_warnings = _run_directory_write_probe(
                    ws_fd, workspace_real, workspace_abs, check
                )
            elif check_type == "command_discoverable":
                result, item_warnings = _run_command_discoverable(check)
            elif check_type == "host_native_or_functional":
                result, item_warnings = _run_host_native_or_functional(check)
            else:  # pragma: no cover - guarded by validate_manifest
                raise TaskReadyError(
                    "INVALID_MANIFEST",
                    f"Unsupported check type '{check_type}'.",
                    check_id=check.get("id"),
                )

            results.append(result)
            warnings.extend(item_warnings)

            if not result["required"] and result["status"] != STATUS_PASS:
                warnings.append(
                    f"Optional check '{result['id']}' ended with status {result['status']}: "
                    f"{result['observation']}"
                )
    finally:
        if ws_fd is not None:
            os.close(ws_fd)

    req_pass = sum(
        1 for item in results if item["required"] and item["status"] == STATUS_PASS
    )
    req_fail = sum(
        1 for item in results if item["required"] and item["status"] == STATUS_FAIL
    )
    req_not_tested = sum(
        1
        for item in results
        if item["required"] and item["status"] == STATUS_NOT_TESTED
    )
    req_needs_approval = sum(
        1
        for item in results
        if item["required"] and item["status"] == STATUS_NEEDS_APPROVAL
    )
    req_total = req_pass + req_fail + req_not_tested + req_needs_approval

    if req_fail > 0:
        verdict = VERDICT_BLOCKED
        exit_code = EXIT_BLOCKED
    elif req_not_tested > 0 or req_needs_approval > 0:
        verdict = VERDICT_NEEDS_ACTION
        exit_code = EXIT_NEEDS_ACTION
    else:
        verdict = VERDICT_READY
        exit_code = EXIT_READY

    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "task_id": manifest["task_id"],
        "goal": manifest["goal"],
        "checked_at": _now_iso(),
        "scope": "local_manifest_only",
        "environment": _environment_summary(),
        "local_verdict": verdict,
        "exit_code": exit_code,
        "summary": {
            "total": len(results),
            "required_total": req_total,
            "required_pass": req_pass,
            "required_fail": req_fail,
            "required_not_tested": req_not_tested,
            "required_needs_approval": req_needs_approval,
            "optional_warnings": sum(
                1
                for item in results
                if not item["required"] and item["status"] != STATUS_PASS
            ),
        },
        "checks": results,
        "warnings": warnings,
        "notes": [
            "This verdict covers only local manifest checks within the authorized workspace at check time.",
            "Command discovery proves PATH availability only and does not prove task-level execution works.",
            "Host-native capabilities and user approvals must be verified directly in the active host session.",
            "Callers must sanitize manifest fields; relative workspace paths appear in check targets by design.",
        ],
    }
    return payload, exit_code


def load_manifest_file(manifest_path: Path) -> Dict[str, Any]:
    """Load and validate a UTF-8 JSON manifest file safely (may reside outside workspace)."""
    try:
        st = os.stat(str(manifest_path))
    except FileNotFoundError:
        raise TaskReadyError("MANIFEST_NOT_FOUND", "Manifest file does not exist.")
    except OSError as exc:
        raise TaskReadyError(
            "MANIFEST_UNREADABLE",
            f"Cannot inspect manifest file: {_sanitize_os_error(exc)}.",
        )

    if not stat.S_ISREG(st.st_mode):
        raise TaskReadyError(
            "INVALID_MANIFEST", "Manifest path must be a regular file."
        )
    if st.st_size > MAX_MANIFEST_BYTES:
        raise TaskReadyError(
            "INVALID_MANIFEST",
            f"Manifest file exceeds size limit ({MAX_MANIFEST_BYTES} bytes).",
        )

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise TaskReadyError(
            "INVALID_MANIFEST", "Manifest file must be valid UTF-8 without binary data."
        )
    except OSError as exc:
        raise TaskReadyError(
            "MANIFEST_UNREADABLE",
            f"Cannot read manifest file: {_sanitize_os_error(exc)}.",
        )

    if raw_text.startswith("\ufeff"):
        raise TaskReadyError(
            "INVALID_MANIFEST", "Manifest file must be UTF-8 without BOM."
        )

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise TaskReadyError(
            "INVALID_JSON",
            f"Manifest JSON syntax error at line {exc.lineno}, column {exc.colno}.",
        )

    return validate_manifest(parsed)


def _error_payload(
    err: TaskReadyError, *, task_id: Optional[str] = None
) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "goal": None,
        "checked_at": _now_iso(),
        "scope": "local_manifest_only",
        "environment": _environment_summary(),
        "local_verdict": VERDICT_ERROR,
        "exit_code": EXIT_ERROR,
        "error": {
            "code": err.code,
            "message": err.message,
            "check_id": err.check_id,
            "relative_target": err.relative_target,
        },
        "checks": [],
        "warnings": [],
    }


def _build_parser() -> _StrictArgumentParser:
    parser = _StrictArgumentParser(
        prog="taskready.py",
        description="Deterministic local pre-flight readiness checker for AI agent tasks.",
    )
    parser.add_argument(
        "--workspace",
        required=True,
        help="Authorized workspace root directory for all local file/directory checks.",
    )
    parser.add_argument(
        "--manifest",
        required=True,
        help="Path to the TaskReady schema v1 JSON manifest file (may reside outside workspace).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    task_id: Optional[str] = None

    try:
        args = parser.parse_args(argv)
        manifest = load_manifest_file(Path(args.manifest))
        task_id = manifest["task_id"]
        payload, exit_code = evaluate_manifest(Path(args.workspace), manifest)
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return exit_code
    except TaskReadyError as err:
        payload = _error_payload(err, task_id=task_id)
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        detail = f"[{err.code}]"
        if err.check_id:
            detail += f" check={err.check_id}"
        sys.stderr.write(f"taskready error {detail}: {err.message}\n")
        return EXIT_ERROR
    except Exception as exc:  # pragma: no cover - defensive catch-all
        err = TaskReadyError(
            "INTERNAL_ERROR",
            f"Unexpected checker error ({exc.__class__.__name__}).",
        )
        payload = _error_payload(err, task_id=task_id)
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        sys.stderr.write(f"taskready error [{err.code}]: {err.message}\n")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
