---
name: taskready
description: >-
  Run a task-scoped, non-destructive pre-flight readiness check before starting
  a complex agent execution task. Use when the user asks to verify whether the
  current session actually has the required tools, dependencies, readable input
  files, writable output directories, functional command execution, or human
  approvals needed for a specific task. Do not use for casual chat, pure
  writing/polishing requests, or general Q&A with no execution prerequisites.
---

# TaskReady Pre-Flight Readiness Workflow

Verify real, current-session execution readiness before starting a complex task. Never treat tool installation, account login, previous-session results, or verbal user claims as current-session pass evidence.

Refer to [references/check-contract.md](references/check-contract.md) for the full schema v1 contract, status definitions, exit codes, and report requirements.

## Core Boundaries

- **Scope strictly to the user's task and authorized workspace.** Do not scan the home directory, read unrelated files, read secrets/tokens/cookies/environment variable values, or touch paths outside the authorized workspace.
- **Never auto-remediate.** Do not install missing packages, create unauthorized directories, modify permissions, change global settings, bypass approvals, or start full production when only a readiness check was requested.
- **Separate local checks from host-native/functional checks.** The Python script checks only deterministic local prerequisites inside the authorized workspace. It cannot see host tools, logins, or approvals, and locating a command on `PATH` does not prove task functionality works.
- **Honest evidence only.** Never fabricate tool calls, probe results, or `PASS` verdicts. Never drop a required check or downgrade it to optional to make a task look `READY`.

## Step-by-Step Procedure

1. **Extract the Task Contract**
   - Identify the task goal, authorized workspace root, required and optional inputs, output directories, external CLI dependencies, host-native tools, required approvals, and minimal safe smoke checks.
   - If the task scope or authorized workspace is missing or ambiguous, stop and ask the user to clarify rather than guessing.

2. **Build a Schema v1 Local Manifest**
   - Construct a UTF-8 JSON manifest conforming to [references/check-contract.md](references/check-contract.md) with at least one `required: true` check.
   - Pre-sanitize `task_id`, check `id`, `goal`, `description`, `action_needed`, and relative paths before writing the manifest (do not put private host paths, personal identifiers, URL query strings, or tokens into manifest fields).
   - Use only the 5 frozen check types:
     - `file_readable`: regular file readability inside workspace
     - `directory_exists`: directory presence only (not writability)
     - `directory_write_probe`: atomic temp-file write/read/cleanup in an existing authorized directory
     - `command_discoverable`: `PATH` lookup only (does not execute the command)
     - `host_native_or_functional`: placeholder for any task-level functional smoke test, host-native tool check, or approval-gated action (`requires_approval: true` when explicit user approval is required)
   - Write the manifest to a temporary file inside a safe scratch location or authorized temporary path without overwriting user files, and clean it up after running (unless the user asked to keep it).

3. **Run the Local Python Checker**
   - Resolve `<skill-root>` from the actual path of this loaded `SKILL.md` file (never assume the current working directory equals `<skill-root>`). The checker script lives at [scripts/taskready.py](scripts/taskready.py) relative to this skill root.
   - Execute via Python 3.9+ without relying on executable file permissions:
     ```sh
     python3 "<skill-root>/scripts/taskready.py" --workspace "<authorized-workspace>" --manifest "<manifest.json>"
     ```
   - Inspect both the exit code (`0` = local `READY`, `1` = `BLOCKED`, `2` = `NEEDS_ACTION`, `3` = `ERROR`) and the JSON output on `stdout`.
   - Retain the sanitized local checker JSON result for traceability. If exit code is `3`, fix manifest/path issues (or report security rejection) before proceeding.

4. **Perform Authorized Host-Session Probes (When Needed)**
   - For each `host_native_or_functional` check:
     - If the action requires user approval (e.g., external writes, publishing, sending, login, destructive actions) and approval has not been granted, keep status `NEEDS_APPROVAL` and state the exact approval action needed.
     - If the required tool/capability is unavailable, invisible, or cannot be safely probed in this session, keep status `NOT_TESTED` (or `FAIL` if a real authorized probe explicitly failed).
     - Only when the probe is low-risk, task-scoped, non-destructive, and authorized in the current session, run a minimal functional smoke test using the host's real tools and record the direct observation with evidence source `host_session`.
   - A command version check alone is not functional evidence if the task requires real conversion, processing, or API execution.

5. **Compute the Final Task Verdict**
   - Merge local checker results and direct host-session observations using strict precedence:
     - `BLOCKED`: at least one required check is `FAIL`.
     - `NEEDS_ACTION`: no required `FAIL`, and at least one required check is `NOT_TESTED` or `NEEDS_APPROVAL`.
     - `READY`: every required check is `PASS` (include any optional failures/warnings explicitly).
   - Never promote `NOT_TESTED` or `NEEDS_APPROVAL` to `PASS` without direct current-session evidence.

6. **Deliver the Sanitized Markdown Readiness Report**
   - Present a concise Markdown report containing:
     - Task ID, Goal, Check Timestamp, Environment summary (OS/arch/Python; omit private absolute home paths and account details), and Final Verdict.
     - Per-check table: ID, Required/Optional, Status, Real Action, Brief Observation, Evidence Source (`local_checker` / `host_session` / `user_approval`), and Limitation or Failure Reason.
     - Optional warnings, exact Required User Actions, Whether to Proceed, and the single explicit Next Step.
   - Omit raw file contents, secrets, tokens, query strings, environment variable values, and private user directories.
   - If the user asked only for a readiness check, **stop here** and do not begin full production. Pre-flight verification does not expand task authorization.
