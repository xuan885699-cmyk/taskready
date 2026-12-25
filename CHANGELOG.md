# Changelog

All notable changes to TaskReady will be documented in this file.

## [Unreleased] — documentation and CI follow-up

- Public CI pinned to Ubuntu 24.04; Python 3.9, 3.11 and 3.12 passed in [run #2](https://github.com/xuan885699-cmyk/taskready/actions/runs/51747007182).
- Updated bilingual installation and verification documentation to reflect the public release. No Skill or checker behavior changes; the original release tag remains unchanged.

## [0.1.0] - 2026-12-25

### Added
- Standard Agent Skill package at `.agents/skills/taskready/`:
  - `SKILL.md`: task-scoped pre-flight readiness workflow separating local deterministic checks from host-session functional probes and human approval gates.
  - `scripts/taskready.py`: Python 3.9+ standard-library local readiness checker implementing schema v1 validation, strict workspace containment, 5 frozen check types (`file_readable`, `directory_exists`, `directory_write_probe`, `command_discoverable`, `host_native_or_functional`), deterministic UTF-8 JSON output, and exit codes `0`/`1`/`2`/`3`.
  - `references/check-contract.md`: frozen V0.1 data contract, state model, security boundaries, and report template.
- Synthetic example manifests in `examples/` (`ready.json`, `blocked.json`, `needs-action.json`).
- Standard-library `unittest` suite in `tests/test_taskready.py` covering test matrix T01–T16, bundled examples, and TOCTOU/privacy regression tests (31 tests).
- Open-source repository documentation (`README.md`, `README.zh-CN.md`, `LICENSE`, `.gitignore`) and minimal GitHub Actions test workflow (`.github/workflows/test.yml`).

### Fixed (2026-12-25 Pre-release Security & Privacy Hardening)
- Replaced string-path check-then-open traversal on POSIX (`macOS` / `Linux`) with descriptor-pinned `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` traversal and `dir_fd`-pinned atomic write-probe create/read/unlink (`O_CREAT | O_EXCL | O_NOFOLLOW`), mitigating path-component symlink-swap TOCTOU races while retaining a `realpath` fallback on non-`dir_fd` platforms.
- Tightened `task_id` and check `id` validation to reject path separators, colons, query markers, whitespace, and secret-like tokens without echoing rejected values or traversal paths in stdout/stderr.
- Added defense-in-depth redaction with explicit warnings for common absolute paths, `file://` URIs, URL queries/auth, and common secret/token formats in manifest free-text fields (`goal`, `description`, `action_needed`).
- Clarified per-OS path containment limits, caller sanitization obligations, external `--manifest` path behavior, and first-time `cp -R` installation guidance in `README.md`, `README.zh-CN.md`, `SKILL.md`, and `references/check-contract.md`.
- Added 8 deterministic regression tests (`test_r01`–`test_r08`) for directory-swap/symlink-swap TOCTOU races, relative symlink escapes, symlink loops, identifier privacy rejection, text field redaction, non-echoing error outputs, and fallback mode containment.

- Added R09/R10 to ensure unknown manifest field names and values are not echoed in error output.

### Verification status
- Founder reported native discovery, explicit invocation, READY and text-only negative checks in Codex and Antigravity. Raw host traces are not included in this repository.
- Native BLOCKED and NEEDS_ACTION host trials remain to be evidenced.
- [v0.1.0](https://github.com/xuan885699-cmyk/taskready/releases/tag/v0.1.0) was publicly released on 2026-12-25. See the post-release CI fix above.
