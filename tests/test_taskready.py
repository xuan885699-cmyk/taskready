"""Unit and integration tests for TaskReady V0.1 local readiness checker.

Covers frozen test matrix T01-T16 using Python standard library unittest only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".agents" / "skills" / "taskready" / "scripts" / "taskready.py"
EXAMPLES_DIR = REPO_ROOT / "examples"


def _load_module():
    spec = importlib.util.spec_from_file_location("taskready_mod", str(SCRIPT_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TASKREADY = _load_module()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TaskReadyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_root = tempfile.TemporaryDirectory(prefix="taskready-test-")
        self.root = Path(self._tmp_root.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.manifests = self.root / "manifests"
        self.manifests.mkdir()

    def tearDown(self) -> None:
        # Ensure any temporarily chmod'd paths are writable before cleanup.
        for dirpath, dirnames, filenames in os.walk(self.root):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fname in filenames:
                fpath = Path(dirpath) / fname
                if not fpath.is_symlink():
                    try:
                        os.chmod(fpath, 0o600)
                    except OSError:
                        pass
        self._tmp_root.cleanup()

    def _write_manifest(self, payload: object, name: str = "manifest.json") -> Path:
        path = self.manifests / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def _run_cli(
        self,
        manifest_path: Path,
        workspace: Path | None = None,
        cwd: Path | None = None,
    ) -> tuple[int, dict, str]:
        ws = workspace if workspace is not None else self.workspace
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--workspace",
                str(ws),
                "--manifest",
                str(manifest_path),
            ],
            cwd=str(cwd) if cwd is not None else str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        parsed = json.loads(proc.stdout)
        return proc.returncode, parsed, proc.stderr

    # T01: Correct local required input, output, and command discovery
    def test_t01_ready_local_checks(self) -> None:
        (self.workspace / "fixtures").mkdir()
        (self.workspace / "out").mkdir()
        (self.workspace / "fixtures" / "sample.txt").write_text(
            "synthetic sample\n", encoding="utf-8"
        )
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t01-ready",
                "goal": "Verify local required checks pass cleanly.",
                "checks": [
                    {
                        "id": "input",
                        "type": "file_readable",
                        "required": True,
                        "path": "fixtures/sample.txt",
                    },
                    {
                        "id": "input-dir",
                        "type": "directory_exists",
                        "required": True,
                        "path": "fixtures",
                    },
                    {
                        "id": "output",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "out",
                    },
                    {
                        "id": "python",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                ],
            }
        )
        rc, data, stderr = self._run_cli(manifest)
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(data["local_verdict"], "READY")
        self.assertEqual(data["scope"], "local_manifest_only")
        self.assertEqual(data["summary"]["required_pass"], 4)
        self.assertEqual(data["warnings"], [])
        cmd_check = [c for c in data["checks"] if c["id"] == "python"][0]
        self.assertIn("discovery", cmd_check["observation"].lower())

    # T02: Missing required file
    def test_t02_missing_required_file_blocked(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t02-missing",
                "goal": "Detect missing required input.",
                "checks": [
                    {
                        "id": "missing",
                        "type": "file_readable",
                        "required": True,
                        "path": "fixtures/does-not-exist.txt",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(data["local_verdict"], "BLOCKED")
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertEqual(data["checks"][0]["error_code"], "FILE_NOT_FOUND")

    # T03 (real OS): Unreadable regular file fails rather than treating existence as readable
    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        "Root bypasses POSIX file read mode bits.",
    )
    def test_t03_real_unreadable_file_fails(self) -> None:
        secret_file = self.workspace / "locked.txt"
        secret_file.write_text("locked content", encoding="utf-8")
        os.chmod(secret_file, 0o000)
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t03-real-perm",
                "goal": "Verify unreadable file fails.",
                "checks": [
                    {
                        "id": "locked",
                        "type": "file_readable",
                        "required": True,
                        "path": "locked.txt",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(data["local_verdict"], "BLOCKED")
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertEqual(data["checks"][0]["error_code"], "FILE_NOT_READABLE")

    # T03 (simulated mock): Controlled mock for open PermissionError branch
    def test_t03_simulated_open_permission_error(self) -> None:
        target = self.workspace / "mocked.txt"
        target.write_text("sample", encoding="utf-8")
        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "t03-simulated",
                "goal": "Simulated open permission failure.",
                "checks": [
                    {
                        "id": "mocked",
                        "type": "file_readable",
                        "required": True,
                        "path": "mocked.txt",
                    }
                ],
            }
        )
        real_open = os.open

        def _deny_target(path, flags, *args, **kwargs):
            if path == "mocked.txt" or str(path).endswith("mocked.txt"):
                raise PermissionError(13, "Permission denied")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(TASKREADY.os, "open", side_effect=_deny_target):
            payload, rc = TASKREADY.evaluate_manifest(self.workspace, manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(payload["local_verdict"], "BLOCKED")
        self.assertEqual(payload["checks"][0]["status"], "FAIL")
        self.assertEqual(payload["checks"][0]["error_code"], "FILE_NOT_READABLE")

    # T03 (non-regular files): Directory and FIFO rejected by file_readable without blocking
    def test_t03_non_regular_file_rejected(self) -> None:
        subdir = self.workspace / "adir"
        subdir.mkdir()
        checks = [
            {
                "id": "is-dir",
                "type": "file_readable",
                "required": True,
                "path": "adir",
            }
        ]
        if hasattr(os, "mkfifo"):
            fifo = self.workspace / "pipe.fifo"
            os.mkfifo(fifo)
            checks.append(
                {
                    "id": "is-fifo",
                    "type": "file_readable",
                    "required": True,
                    "path": "pipe.fifo",
                }
            )
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t03-non-regular",
                "goal": "Reject non-regular files.",
                "checks": checks,
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        for item in data["checks"]:
            self.assertEqual(item["status"], "FAIL")
            self.assertEqual(item["error_code"], "NOT_REGULAR_FILE")

    # T04: Output directory missing, non-directory, and real/simulated write failure
    def test_t04_output_missing_or_not_dir_not_autocreated(self) -> None:
        not_a_dir = self.workspace / "file_as_out"
        not_a_dir.write_text("not a dir", encoding="utf-8")
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t04-output",
                "goal": "Ensure missing output dir is not auto-created.",
                "checks": [
                    {
                        "id": "missing-out",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "does-not-exist",
                    },
                    {
                        "id": "file-out",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "file_as_out",
                    },
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertFalse((self.workspace / "does-not-exist").exists())
        self.assertEqual(data["checks"][0]["error_code"], "DIRECTORY_NOT_FOUND")
        self.assertEqual(data["checks"][1]["error_code"], "NOT_A_DIRECTORY")

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        "Root bypasses POSIX directory write mode bits.",
    )
    def test_t04_real_readonly_output_dir_fails(self) -> None:
        ro_dir = self.workspace / "ro_out"
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o555)
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t04-real-ro",
                "goal": "Verify read-only directory fails write probe.",
                "checks": [
                    {
                        "id": "ro-out",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "ro_out",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertEqual(data["checks"][0]["error_code"], "DIRECTORY_NOT_WRITABLE")

    def test_t04_simulated_write_probe_permission_error(self) -> None:
        out_dir = self.workspace / "sim_out"
        out_dir.mkdir()
        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "t04-simulated",
                "goal": "Simulated directory write failure.",
                "checks": [
                    {
                        "id": "sim-out",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "sim_out",
                    }
                ],
            }
        )
        real_open = os.open

        def _deny_probe_create(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                raise PermissionError(13, "Permission denied")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(TASKREADY.os, "open", side_effect=_deny_probe_create):
            payload, rc = TASKREADY.evaluate_manifest(self.workspace, manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(payload["checks"][0]["error_code"], "DIRECTORY_NOT_WRITABLE")

    # T05: Chinese & space paths; invoked from a different working directory
    def test_t05_chinese_and_space_paths_from_other_cwd(self) -> None:
        ws_cn = self.root / "测试 工作区"
        (ws_cn / "输入 素材").mkdir(parents=True)
        (ws_cn / "输出 目录").mkdir(parents=True)
        (ws_cn / "输入 素材" / "样例 文件.txt").write_text(
            "中文内容测试\n", encoding="utf-8"
        )
        other_cwd = self.root / "unrelated cwd"
        other_cwd.mkdir()
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t05-中文-spaces",
                "goal": "测试中文路径和空格路径在不同工作目录下调用。",
                "checks": [
                    {
                        "id": "中文输入",
                        "type": "file_readable",
                        "required": True,
                        "path": "输入 素材/样例 文件.txt",
                    },
                    {
                        "id": "中文输出",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "输出 目录",
                    },
                ],
            }
        )
        rc, data, stderr = self._run_cli(manifest, workspace=ws_cn, cwd=other_cwd)
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(data["local_verdict"], "READY")
        self.assertEqual(data["checks"][0]["target"], "输入 素材/样例 文件.txt")
        self.assertEqual(list((ws_cn / "输出 目录").iterdir()), [])

    # T06: Write probe never overwrites existing files and cleans up its own probe
    def test_t06_write_probe_preserves_existing_files(self) -> None:
        out_dir = self.workspace / "out"
        out_dir.mkdir()
        existing_probe = out_dir / "probe.txt"
        existing_probe.write_text("DO NOT OVERWRITE", encoding="utf-8")
        other_file = out_dir / "keep.txt"
        other_file.write_text("ORIGINAL", encoding="utf-8")
        before_hashes = {
            "probe.txt": _sha256(existing_probe),
            "keep.txt": _sha256(other_file),
        }
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t06-preserve",
                "goal": "Ensure write probe never overwrites existing files.",
                "checks": [
                    {
                        "id": "out-probe",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "out",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 0)
        self.assertEqual(data["local_verdict"], "READY")
        self.assertEqual(sorted(p.name for p in out_dir.iterdir()), ["keep.txt", "probe.txt"])
        self.assertEqual(_sha256(existing_probe), before_hashes["probe.txt"])
        self.assertEqual(_sha256(other_file), before_hashes["keep.txt"])

    # T07: Path traversal, absolute paths, escaping symlinks, and dangling outside symlinks
    def test_t07_security_path_escapes_rejected(self) -> None:
        outside_file = self.outside / "secret.txt"
        outside_file.write_text("OUTSIDE_SECRET", encoding="utf-8")
        outside_dir = self.outside / "out_dir"
        outside_dir.mkdir()

        # Traversal
        m_trav = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-trav",
                "goal": "Reject traversal.",
                "checks": [
                    {
                        "id": "trav",
                        "type": "file_readable",
                        "required": True,
                        "path": "../outside/secret.txt",
                    }
                ],
            },
            "trav.json",
        )
        rc, data, _ = self._run_cli(m_trav)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")

        # Absolute path
        m_abs = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-abs",
                "goal": "Reject absolute path.",
                "checks": [
                    {
                        "id": "abs",
                        "type": "file_readable",
                        "required": True,
                        "path": str(outside_file),
                    }
                ],
            },
            "abs.json",
        )
        rc, data, _ = self._run_cli(m_abs)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")

        # Escaping file symlink (even if optional!)
        link_file = self.workspace / "evil_file_link"
        os.symlink(outside_file, link_file)
        m_link = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-symlink-file",
                "goal": "Reject symlink escape even when optional.",
                "checks": [
                    {
                        "id": "ok-cmd",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                    {
                        "id": "evil-link",
                        "type": "file_readable",
                        "required": False,
                        "path": "evil_file_link",
                    },
                ],
            },
            "link_file.json",
        )
        rc, data, _ = self._run_cli(m_link)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")

        # Escaping directory symlink on write probe -> zero writes outside!
        link_dir = self.workspace / "evil_dir_link"
        os.symlink(outside_dir, link_dir)
        m_link_dir = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-symlink-dir",
                "goal": "Reject directory symlink escape.",
                "checks": [
                    {
                        "id": "evil-dir",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "evil_dir_link",
                    }
                ],
            },
            "link_dir.json",
        )
        rc, data, _ = self._run_cli(m_link_dir)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")
        self.assertEqual(list(outside_dir.iterdir()), [])

        # Dangling symlink pointing outside workspace
        dangling = self.workspace / "dangling_out"
        os.symlink(self.outside / "nonexistent.txt", dangling)
        m_dang = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-dangling",
                "goal": "Reject dangling symlink escaping workspace.",
                "checks": [
                    {
                        "id": "dangling",
                        "type": "file_readable",
                        "required": True,
                        "path": "dangling_out",
                    }
                ],
            },
            "dangling.json",
        )
        rc, data, _ = self._run_cli(m_dang)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")

        # In-workspace symlink is permitted
        inner_target = self.workspace / "inner.txt"
        inner_target.write_text("ok", encoding="utf-8")
        inner_link = self.workspace / "inner_link.txt"
        os.symlink(inner_target, inner_link)
        m_inner = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t07-inner-link",
                "goal": "Allow symlink staying inside workspace.",
                "checks": [
                    {
                        "id": "inner",
                        "type": "file_readable",
                        "required": True,
                        "path": "inner_link.txt",
                    }
                ],
            },
            "inner.json",
        )
        rc, data, _ = self._run_cli(m_inner)
        self.assertEqual(rc, 0)
        self.assertEqual(data["local_verdict"], "READY")

    # T08: Nonexistent external command
    def test_t08_nonexistent_command_fails_without_installing(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t08-cmd-missing",
                "goal": "Detect missing command.",
                "checks": [
                    {
                        "id": "missing-cmd",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "taskready-nonexistent-binary-999",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(data["local_verdict"], "BLOCKED")
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertEqual(data["checks"][0]["error_code"], "COMMAND_NOT_FOUND")

    # T09: Command discovered but functional check not tested -> NEEDS_ACTION (2)
    def test_t09_command_discovered_but_function_untested(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t09-func-untested",
                "goal": "Separate command discovery from functional verification.",
                "checks": [
                    {
                        "id": "py-discover",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                    {
                        "id": "py-smoke",
                        "type": "host_native_or_functional",
                        "required": True,
                        "description": "Execute minimal task smoke probe in host session.",
                    },
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 2)
        self.assertEqual(data["local_verdict"], "NEEDS_ACTION")
        self.assertEqual(data["checks"][0]["status"], "PASS")
        self.assertEqual(data["checks"][1]["status"], "NOT_TESTED")
        self.assertEqual(data["checks"][1]["evidence_source"], "host_session_required")

    # T10: Approval-gated or invisible host capability cannot PASS; status spoofing rejected
    def test_t10_approval_required_and_no_status_spoofing(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t10-approval",
                "goal": "Report NEEDS_APPROVAL for approval-gated host capability.",
                "checks": [
                    {
                        "id": "ext-publish",
                        "type": "host_native_or_functional",
                        "required": True,
                        "requires_approval": True,
                        "description": "External write requires explicit user approval.",
                        "action_needed": "User must approve external write.",
                    }
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 2)
        self.assertEqual(data["local_verdict"], "NEEDS_ACTION")
        self.assertEqual(data["checks"][0]["status"], "NEEDS_APPROVAL")
        self.assertEqual(data["summary"]["required_needs_approval"], 1)

        # Attempt to spoof PASS via extra field in manifest -> exit 3
        spoofed = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t10-spoof",
                "goal": "Attempt to spoof PASS.",
                "checks": [
                    {
                        "id": "ext-publish",
                        "type": "host_native_or_functional",
                        "required": True,
                        "description": "Spoofed check.",
                        "status": "PASS",
                    }
                ],
            },
            "spoof.json",
        )
        rc_s, data_s, _ = self._run_cli(spoofed)
        self.assertEqual(rc_s, 3)
        self.assertEqual(data_s["local_verdict"], "ERROR")

    # T11: Optional check fails while all required checks pass -> READY with explicit warning
    def test_t11_optional_failure_warns_without_blocking(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t11-opt-warn",
                "goal": "Optional check failure produces warning on READY.",
                "checks": [
                    {
                        "id": "req-cmd",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                    {
                        "id": "opt-missing",
                        "type": "file_readable",
                        "required": False,
                        "path": "optional.txt",
                    },
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 0)
        self.assertEqual(data["local_verdict"], "READY")
        self.assertEqual(data["summary"]["optional_warnings"], 1)
        self.assertEqual(len(data["warnings"]), 1)
        self.assertIn("opt-missing", data["warnings"][0])

    # T12: Invalid JSON, duplicate IDs, unknown types, empty checks, zero required, bad CLI args
    def test_t12_invalid_manifests_rejected_nonzero(self) -> None:
        bad_json = self.manifests / "bad.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        rc, data, stderr = self._run_cli(bad_json)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "INVALID_JSON")
        self.assertIn("INVALID_JSON", stderr)

        bom_json = self.manifests / "bom.json"
        bom_json.write_bytes(
            b"\xef\xbb\xbf"
            + json.dumps(
                {
                    "schema_version": 1,
                    "task_id": "bom",
                    "goal": "BOM should be rejected.",
                    "checks": [
                        {
                            "id": "c1",
                            "type": "command_discoverable",
                            "required": True,
                            "command": "python3",
                        }
                    ],
                }
            ).encode("utf-8")
        )
        rc, data, _ = self._run_cli(bom_json)
        self.assertEqual(rc, 3)

        cases = [
            # Empty checks
            {"schema_version": 1, "task_id": "empty", "goal": "g", "checks": []},
            # Zero required checks
            {
                "schema_version": 1,
                "task_id": "no-req",
                "goal": "g",
                "checks": [
                    {
                        "id": "opt",
                        "type": "command_discoverable",
                        "required": False,
                        "command": "python3",
                    }
                ],
            },
            # Duplicate IDs
            {
                "schema_version": 1,
                "task_id": "dup",
                "goal": "g",
                "checks": [
                    {
                        "id": "same",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                    {
                        "id": "same",
                        "type": "command_discoverable",
                        "required": False,
                        "command": "python3",
                    },
                ],
            },
            # Unknown type
            {
                "schema_version": 1,
                "task_id": "unk",
                "goal": "g",
                "checks": [
                    {
                        "id": "x",
                        "type": "run_shell",
                        "required": True,
                        "command": "echo hi",
                    }
                ],
            },
            # Bool schema_version
            {
                "schema_version": True,
                "task_id": "bool-ver",
                "goal": "g",
                "checks": [
                    {
                        "id": "c1",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    }
                ],
            },
            # Unknown top-level key
            {
                "schema_version": 1,
                "task_id": "extra",
                "goal": "g",
                "extra_key": 1,
                "checks": [
                    {
                        "id": "c1",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    }
                ],
            },
        ]
        for idx, case in enumerate(cases):
            m = self._write_manifest(case, f"invalid-{idx}.json")
            rc, data, _ = self._run_cli(m)
            self.assertEqual(rc, 3, f"Case {idx} should exit 3")
            self.assertEqual(data["local_verdict"], "ERROR")

        # Missing CLI args must exit 3 (not argparse's default 2)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 3)
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["error"]["code"], "INVALID_ARGUMENTS")

    # T13: BLOCKED takes precedence over NEEDS_ACTION
    def test_t13_blocked_precedence_over_needs_action(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t13-precedence",
                "goal": "Verify BLOCKED outranks NEEDS_ACTION.",
                "checks": [
                    {
                        "id": "missing-file",
                        "type": "file_readable",
                        "required": True,
                        "path": "missing.txt",
                    },
                    {
                        "id": "host-check",
                        "type": "host_native_or_functional",
                        "required": True,
                        "description": "Host smoke check.",
                    },
                ],
            }
        )
        rc, data, _ = self._run_cli(manifest)
        self.assertEqual(rc, 1)
        self.assertEqual(data["local_verdict"], "BLOCKED")
        self.assertEqual(data["summary"]["required_fail"], 1)
        self.assertEqual(data["summary"]["required_not_tested"], 1)

    # T14: Parseable JSON stdout and zero secret/content/path/traceback leakage
    def test_t14_json_contract_and_no_sensitive_leakage(self) -> None:
        sentinel = "TOP_SECRET_FILE_BODY_DO_NOT_EMIT_98765"
        secret_doc = self.workspace / "sample.txt"
        secret_doc.write_text(sentinel, encoding="utf-8")
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "t14-sanitize",
                "goal": "Ensure file content and absolute host paths never leak.",
                "checks": [
                    {
                        "id": "read-sample",
                        "type": "file_readable",
                        "required": True,
                        "path": "sample.txt",
                    }
                ],
            }
        )
        rc, data, stderr = self._run_cli(manifest)
        raw_out = json.dumps(data, ensure_ascii=False)
        self.assertEqual(rc, 0)
        self.assertNotIn(sentinel, raw_out)
        self.assertNotIn(sentinel, stderr)
        self.assertNotIn(str(self.workspace), raw_out)
        self.assertNotIn(str(self.workspace), stderr)
        self.assertNotIn("Traceback", stderr)

    # T15: Source files unchanged, no leftover probes, cleanup failure explicitly reported
    def test_t15_before_after_clean_and_cleanup_failure_reported(self) -> None:
        src = self.workspace / "input.txt"
        src.write_text("immutable data", encoding="utf-8")
        out_dir = self.workspace / "out"
        out_dir.mkdir()
        src_hash = _sha256(src)

        manifest_data = {
            "schema_version": 1,
            "task_id": "t15-cleanup",
            "goal": "Verify source integrity and probe cleanup reporting.",
            "checks": [
                {
                    "id": "src",
                    "type": "file_readable",
                    "required": True,
                    "path": "input.txt",
                },
                {
                    "id": "out",
                    "type": "directory_write_probe",
                    "required": True,
                    "path": "out",
                },
            ],
        }
        manifest = self._write_manifest(manifest_data)
        rc, _, _ = self._run_cli(manifest)
        self.assertEqual(rc, 0)
        self.assertEqual(_sha256(src), src_hash)
        self.assertEqual(list(out_dir.iterdir()), [])

        # Simulated mock: unlink failure must be reported as FAIL + warning (never hidden)
        validated = TASKREADY.validate_manifest(manifest_data)
        with mock.patch.object(
            TASKREADY.os, "unlink", side_effect=PermissionError(13, "Cannot unlink")
        ):
            payload, sim_rc = TASKREADY.evaluate_manifest(self.workspace, validated)
        self.assertEqual(sim_rc, 1)
        self.assertEqual(payload["local_verdict"], "BLOCKED")
        out_check = [c for c in payload["checks"] if c["id"] == "out"][0]
        self.assertEqual(out_check["status"], "FAIL")
        self.assertEqual(out_check["error_code"], "CLEANUP_FAILED")
        self.assertTrue(any("cleanup failed" in w.lower() for w in payload["warnings"]))
        # Clean up the leftover probe created during the simulated unlink failure
        leftovers = list(out_dir.glob(".taskready-probe-*.tmp"))
        self.assertEqual(len(leftovers), 1)
        leftovers[0].unlink()

    # T16: Malicious shell strings and unknown actions are rejected and never executed
    def test_t16_malicious_shell_strings_rejected(self) -> None:
        marker = self.outside / "pwned.txt"
        malicious_commands = [
            f"python3; touch {marker}",
            f"$(touch {marker})",
            "sh -c id",
            "/bin/sh",
            "../bin/sh",
            "python3|cat",
            "-v",
            "python3\nid",
        ]
        for idx, cmd in enumerate(malicious_commands):
            manifest = self._write_manifest(
                {
                    "schema_version": 1,
                    "task_id": f"t16-cmd-{idx}",
                    "goal": "Reject shell metacharacters in command name.",
                    "checks": [
                        {
                            "id": "malicious",
                            "type": "command_discoverable",
                            "required": True,
                            "command": cmd,
                        }
                    ],
                },
                f"mal-{idx}.json",
            )
            rc, data, _ = self._run_cli(manifest)
            self.assertEqual(rc, 3, f"Malicious command not rejected: {cmd!r}")
            self.assertEqual(data["error"]["code"], "COMMAND_SECURITY_VIOLATION")
            self.assertFalse(marker.exists())

    # Verify bundled example manifests against a clean synthetic workspace
    def test_bundled_examples_exit_codes(self) -> None:
        (self.workspace / "fixtures").mkdir()
        (self.workspace / "out").mkdir()
        (self.workspace / "fixtures" / "sample.txt").write_text(
            "example synthetic sample\n", encoding="utf-8"
        )
        expected = [
            ("ready.json", 0, "READY"),
            ("blocked.json", 1, "BLOCKED"),
            ("needs-action.json", 2, "NEEDS_ACTION"),
        ]
        for filename, expected_rc, expected_verdict in expected:
            rc, data, stderr = self._run_cli(EXAMPLES_DIR / filename)
            self.assertEqual(rc, expected_rc, filename)
            self.assertEqual(data["local_verdict"], expected_verdict, filename)
            self.assertEqual(stderr, "", filename)

    # Regression R01: Directory-swap TOCTOU between component open and final file open
    @unittest.skipUnless(
        TASKREADY.SUPPORTS_POSIX_DIR_FD,
        "Requires POSIX dir_fd + O_NOFOLLOW support.",
    )
    def test_r01_toctou_directory_swap_cannot_read_outside_file(self) -> None:
        sub_dir = self.workspace / "sub"
        sub_dir.mkdir()
        in_file = sub_dir / "data.txt"
        in_file.write_text("in", encoding="utf-8")  # 2 bytes

        outside_dir = self.outside / "evil_sub"
        outside_dir.mkdir()
        out_file = outside_dir / "data.txt"
        out_file.write_text("OUTSIDE_SECRET_PAYLOAD_1234567890", encoding="utf-8")

        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "r01-dir-swap",
                "goal": "Verify directory swap mid-traversal does not read outside workspace.",
                "checks": [
                    {
                        "id": "sub-file",
                        "type": "file_readable",
                        "required": True,
                        "path": "sub/data.txt",
                    }
                ],
            }
        )

        real_open = os.open
        swapped = {"done": False}
        moved_sub = self.workspace / "sub_moved"

        def _swap_after_sub_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if path == "sub" and not swapped["done"]:
                # Swap workspace/sub with a symlink pointing outside workspace immediately
                # after 'sub' is opened as a dir_fd.
                os.rename(sub_dir, moved_sub)
                os.symlink(outside_dir, sub_dir)
                swapped["done"] = True
            return fd

        with mock.patch.object(TASKREADY.os, "open", side_effect=_swap_after_sub_open):
            payload, rc = TASKREADY.evaluate_manifest(self.workspace, manifest)

        self.assertTrue(swapped["done"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            payload["environment"]["path_containment_mode"], "posix_dir_fd_nofollow"
        )
        # Descriptor-pinned open read the original 2-byte in-workspace file, NOT outside_dir!
        self.assertIn("2 bytes sampled", payload["checks"][0]["observation"])

    # Regression R02: Final file replaced by escaping symlink right before open -> exit 3
    @unittest.skipUnless(
        TASKREADY.SUPPORTS_POSIX_DIR_FD,
        "Requires POSIX dir_fd + O_NOFOLLOW support.",
    )
    def test_r02_toctou_file_swapped_to_escaping_symlink_rejected(self) -> None:
        sub_dir = self.workspace / "sub"
        sub_dir.mkdir()
        in_file = sub_dir / "data.txt"
        in_file.write_text("inside", encoding="utf-8")
        outside_secret = self.outside / "secret.txt"
        outside_secret.write_text("OUTSIDE_SECRET", encoding="utf-8")

        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "r02-file-swap",
                "goal": "Reject file replaced with escaping symlink before open.",
                "checks": [
                    {
                        "id": "sub-file",
                        "type": "file_readable",
                        "required": True,
                        "path": "sub/data.txt",
                    }
                ],
            }
        )

        real_open = os.open
        swapped = {"done": False}

        def _swap_file_after_sub_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if path == "sub" and not swapped["done"]:
                in_file.unlink()
                os.symlink(outside_secret, in_file)
                swapped["done"] = True
            return fd

        with mock.patch.object(
            TASKREADY.os, "open", side_effect=_swap_file_after_sub_open
        ):
            with self.assertRaises(TASKREADY.TaskReadyError) as ctx:
                TASKREADY.evaluate_manifest(self.workspace, manifest)

        self.assertTrue(swapped["done"])
        self.assertEqual(ctx.exception.code, "PATH_SECURITY_VIOLATION")

    # Regression R03: Write probe directory swapped mid-check -> zero writes outside workspace
    @unittest.skipUnless(
        TASKREADY.SUPPORTS_POSIX_DIR_FD,
        "Requires POSIX dir_fd + O_NOFOLLOW support.",
    )
    def test_r03_toctou_write_probe_directory_swap_isolated(self) -> None:
        out_dir = self.workspace / "out"
        out_dir.mkdir()
        outside_dir = self.outside / "outside_target"
        outside_dir.mkdir()
        moved_out = self.workspace / "out_moved"

        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "r03-write-swap",
                "goal": "Ensure write probe stays pinned to opened directory fd.",
                "checks": [
                    {
                        "id": "out-probe",
                        "type": "directory_write_probe",
                        "required": True,
                        "path": "out",
                    }
                ],
            }
        )

        real_open = os.open
        swapped = {"done": False}

        def _swap_out_after_dir_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if path == "out" and not swapped["done"]:
                os.rename(out_dir, moved_out)
                os.symlink(outside_dir, out_dir)
                swapped["done"] = True
            return fd

        with mock.patch.object(
            TASKREADY.os, "open", side_effect=_swap_out_after_dir_open
        ):
            payload, rc = TASKREADY.evaluate_manifest(self.workspace, manifest)

        self.assertTrue(swapped["done"])
        self.assertEqual(rc, 0)
        self.assertEqual(payload["local_verdict"], "READY")
        self.assertEqual(list(outside_dir.iterdir()), [])
        self.assertEqual(list(moved_out.iterdir()), [])

    # Regression R04: Relative symlink escape and internal symlink loop handled safely
    def test_r04_relative_symlink_escape_and_symlink_loop(self) -> None:
        sub = self.workspace / "sub"
        sub.mkdir()
        outside_file = self.outside / "secret.txt"
        outside_file.write_text("SECRET", encoding="utf-8")
        os.symlink("../../outside/secret.txt", sub / "rel_escape")

        m_esc = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "r04-rel-esc",
                "goal": "Reject relative symlink escaping workspace.",
                "checks": [
                    {
                        "id": "rel-esc",
                        "type": "file_readable",
                        "required": True,
                        "path": "sub/rel_escape",
                    }
                ],
            },
            "r04_esc.json",
        )
        rc, data, stderr = self._run_cli(m_esc)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "PATH_SECURITY_VIOLATION")
        self.assertIsNone(data["error"]["relative_target"])
        self.assertNotIn("secret.txt", stderr)

        # Internal symlink loop must not crash or hang
        os.symlink("loop_b", self.workspace / "loop_a")
        os.symlink("loop_a", self.workspace / "loop_b")
        m_loop = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "r04-loop",
                "goal": "Detect internal symlink loop safely.",
                "checks": [
                    {
                        "id": "loop",
                        "type": "file_readable",
                        "required": True,
                        "path": "loop_a",
                    }
                ],
            },
            "r04_loop.json",
        )
        rc_l, data_l, _ = self._run_cli(m_loop)
        self.assertEqual(rc_l, 1)
        self.assertEqual(data_l["checks"][0]["status"], "FAIL")
        self.assertEqual(data_l["checks"][0]["error_code"], "SYMLINK_LOOP")

    # Regression R05: Privacy - absolute paths in task_id/check_id rejected without echoing
    def test_r05_privacy_path_like_identifiers_rejected_without_echo(self) -> None:
        synthetic_abs = "/Users/synthetic-user/private-project/job-01"
        m_tid = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": synthetic_abs,
                "goal": "Check privacy rejection for task_id.",
                "checks": [
                    {
                        "id": "py",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    }
                ],
            },
            "r05_tid.json",
        )
        rc, data, stderr = self._run_cli(m_tid)
        raw_out = json.dumps(data, ensure_ascii=False)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "INVALID_MANIFEST")
        self.assertIsNone(data["task_id"])
        self.assertNotIn("synthetic-user", raw_out)
        self.assertNotIn("synthetic-user", stderr)

        synthetic_win = r"C:\Users\synthetic-user\secret"
        m_cid = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "r05-cid",
                "goal": "Check privacy rejection for check id.",
                "checks": [
                    {
                        "id": synthetic_win,
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    }
                ],
            },
            "r05_cid.json",
        )
        rc_c, data_c, stderr_c = self._run_cli(m_cid)
        raw_out_c = json.dumps(data_c, ensure_ascii=False)
        self.assertEqual(rc_c, 3)
        self.assertNotIn("synthetic-user", raw_out_c)
        self.assertNotIn("synthetic-user", stderr_c)

    # Regression R06: Privacy - absolute paths, URL queries, and secrets redacted in text fields
    def test_r06_privacy_text_fields_sanitized_with_warning(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "r06-privacy-redact",
                "goal": (
                    "Check /Users/synthetic-user/secret.mp4 and "
                    "https://api.example.invalid/v1?token=SUPERSECRET999 "
                    "using Bearer MY_BEARER_TOKEN_12345"
                ),
                "checks": [
                    {
                        "id": "py",
                        "type": "command_discoverable",
                        "required": True,
                        "command": "python3",
                    },
                    {
                        "id": "host-step",
                        "type": "host_native_or_functional",
                        "required": True,
                        "requires_approval": True,
                        "description": r"Upload C:\Users\synthetic-user\doc.txt with password=TOPSECRET",
                        "action_needed": "Confirm access to file:///tmp/private/key.pem and ghp_1234567890abcdefghij1234567890",
                    },
                ],
            },
            "r06_redact.json",
        )
        rc, data, stderr = self._run_cli(manifest)
        raw_out = json.dumps(data, ensure_ascii=False)
        self.assertEqual(rc, 2)
        self.assertEqual(stderr, "")
        for leaked in (
            "synthetic-user",
            "SUPERSECRET999",
            "MY_BEARER_TOKEN_12345",
            "TOPSECRET",
            "/tmp/private/key.pem",
            "ghp_1234567890abcdefghij1234567890",
        ):
            self.assertNotIn(leaked, raw_out)
        self.assertIn("[REDACTED_PATH]", data["goal"])
        self.assertIn("[REDACTED_QUERY]", data["goal"])
        self.assertIn("[REDACTED_SECRET]", data["goal"])
        self.assertGreaterEqual(len(data["warnings"]), 3)

    # Regression R07: Rejected traversal path is not echoed back in stdout or stderr
    def test_r07_rejected_traversal_path_not_echoed(self) -> None:
        manifest = self._write_manifest(
            {
                "schema_version": 1,
                "task_id": "r07-no-echo",
                "goal": "Ensure rejected traversal path is not echoed.",
                "checks": [
                    {
                        "id": "trav",
                        "type": "file_readable",
                        "required": True,
                        "path": "../../synthetic-private-dir/secret.txt",
                    }
                ],
            },
            "r07_no_echo.json",
        )
        rc, data, stderr = self._run_cli(manifest)
        raw_out = json.dumps(data, ensure_ascii=False)
        self.assertEqual(rc, 3)
        self.assertIsNone(data["error"]["relative_target"])
        self.assertNotIn("synthetic-private-dir", raw_out)
        self.assertNotIn("synthetic-private-dir", stderr)

    # Regression R08: Non-dir_fd fallback mode still enforces canonical realpath containment
    def test_r08_realpath_fallback_mode_still_blocks_escape(self) -> None:
        outside_file = self.outside / "secret.txt"
        outside_file.write_text("OUTSIDE", encoding="utf-8")
        os.symlink(outside_file, self.workspace / "escape_link")
        manifest = TASKREADY.validate_manifest(
            {
                "schema_version": 1,
                "task_id": "r08-fallback",
                "goal": "Verify fallback mode blocks escaping symlink.",
                "checks": [
                    {
                        "id": "esc",
                        "type": "file_readable",
                        "required": True,
                        "path": "escape_link",
                    }
                ],
            }
        )
        with mock.patch.object(TASKREADY, "SUPPORTS_POSIX_DIR_FD", False):
            with self.assertRaises(TASKREADY.TaskReadyError) as ctx:
                TASKREADY.evaluate_manifest(self.workspace, manifest)
        self.assertEqual(ctx.exception.code, "PATH_SECURITY_VIOLATION")


    def test_r09_unknown_top_field_does_not_echo_name_or_value(self) -> None:
        manifest = self._write_manifest({
            "schema_version": 1,
            "task_id": "r09",
            "goal": "Synthetic validation",
            "checks": [{"id": "dir", "type": "directory_exists", "required": True, "path": "."}],
            "password=SYNTHETIC_FIELD_NAME": "SYNTHETIC_FIELD_VALUE",
        })
        rc, data, stderr = self._run_cli(manifest)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "INVALID_MANIFEST")
        for marker in ("SYNTHETIC_FIELD_NAME", "SYNTHETIC_FIELD_VALUE"):
            self.assertNotIn(marker, json.dumps(data))
            self.assertNotIn(marker, stderr)

    def test_r10_unknown_check_field_does_not_echo_name_or_value(self) -> None:
        manifest = self._write_manifest({
            "schema_version": 1,
            "task_id": "r10",
            "goal": "Synthetic validation",
            "checks": [{
                "id": "dir", "type": "directory_exists", "required": True, "path": ".",
                "password=SYNTHETIC_FIELD_NAME": "SYNTHETIC_FIELD_VALUE",
            }],
        })
        rc, data, stderr = self._run_cli(manifest)
        self.assertEqual(rc, 3)
        self.assertEqual(data["error"]["code"], "INVALID_MANIFEST")
        for marker in ("SYNTHETIC_FIELD_NAME", "SYNTHETIC_FIELD_VALUE"):
            self.assertNotIn(marker, json.dumps(data))
            self.assertNotIn(marker, stderr)


if __name__ == "__main__":
    unittest.main()
