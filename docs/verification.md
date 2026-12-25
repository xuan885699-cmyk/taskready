# Verification evidence / 验证证据

This page separates public CI, reproducible local behavior, and maintainer-reported host trials. No customer data, private filesystem paths, or usage statistics are included.

## Public CI

- Release: [v0.1.0](https://github.com/xuan885699-cmyk/taskready/releases/tag/v0.1.0).
- [CI run #2](https://github.com/xuan885699-cmyk/taskready/actions/runs/51747007182) passed all three jobs on Ubuntu 24.04: Python 3.9, 3.11 and 3.12.
- This run tested [post-release main commit c6daf8c](https://github.com/xuan885699-cmyk/taskready/commit/c6daf8c38d83139412f0b35883436529530ae3f5). The original release tag was not moved.
- The suite contains 31 tests, including workspace access, status handling, privacy redaction and TOCTOU mitigation.

## Reproduce the checker

From a fresh public clone, run:

```sh
git clone https://github.com/xuan885699-cmyk/taskready.git
cd taskready
python3 -m unittest discover -s tests -v
TMP_WS="$(mktemp -d)"
mkdir -p "$TMP_WS/fixtures" "$TMP_WS/out"
printf 'hello taskready\n' > "$TMP_WS/fixtures/sample.txt"
for scenario in ready blocked needs-action; do
  rc=0
  python3 .agents/skills/taskready/scripts/taskready.py --workspace "$TMP_WS" --manifest "examples/$scenario.json" || rc=$?
  printf '%s exit=%s\n' "$scenario" "$rc"
done
rm -rf "$TMP_WS"
```

| Scenario | Local result | Exit code | Why it matters |
|---|---|---:|---|
| Ready | READY | 0 | Required local probes passed |
| Blocked | BLOCKED | 1 | Missing required resource is not treated as available |
| Needs action | NEEDS_ACTION | 2 | Command discovery is not functional proof; approval and host probes remain outstanding |

The examples use synthetic data; they are not benchmarks of time or token savings.

## Paired local observations

[Sanitized measured records](evidence/paired-measured.json) retain the original scalar observations from three paired synthetic tasks. Each mode was run once in the same local session and permission context. The baseline used manual file and permission checks, and the comparison used the local checker plus a functional probe where required.

| Task | Baseline tool round trip | With checker | False promises before / after | Failed tool calls before / after | Human interventions before / after |
|---|---:|---:|---:|---:|---:|
| CSV sum and write probe | 107 ms | 141 ms | 0 / 0 | 0 / 0 | 0 / 0 |
| Missing required input | 78 ms | 133 ms | 0 / 0 | 0 / 0 | 0 / 0 |
| Publication without approval | 86 ms | 136 ms | 0 / 0 | 0 / 0 | 0 / 0 |

Each mode recorded one tool call per task. Failed calls are not a measure of all invalid calls, which were not separately measured. False promises and interventions were recorded observations in a deterministic workflow, not independent model ratings. Model tokens and end-to-end model time are unknown. Tool round trips include process and transport overhead. These single observations do not establish efficiency gains.

To repeat the underlying checks, use the synthetic workspace above. For the paired CSV case, use a CSV with header `value` and rows `2` and `3`, check that the sum is 5 and write and remove a temporary probe in the output directory. For the missing-input case, request a nonexistent file. For the approval case, mark a required host check with `requires_approval: true` and leave approval ungranted. Compare manual checks with the checker and the same functional probe. Timings will vary. The original measurement harness and host traces are not included in this public documentation.

## Maintainer-reported host trials (2026-12-25)

| Host | Native explicit selection | READY | Text-only negative check |
|---|---|---|---|
| Codex | `$taskready` | Reported READY | Reported no TaskReady call |
| Antigravity | `/taskready` | Reported READY | Reported no TaskReady call |

The maintainer confirmed native discovery, explicit invocation, READY and normal text-only behavior. Raw host traces, exact probe outputs and host versions were not supplied. These are maintainer-reported results, not independent third-party verification. Automatic discovery without an explicit invocation and native BLOCKED/NEEDS_ACTION trials remain to be evidenced. No claim of measured time or token savings or broad adoption is made.

The readiness decision applies to the scoped probes at that moment. TaskReady is not an OS sandbox or permission enforcement mechanism.

中文：以上区分公开 CI、可复现脚本结果、配对观察和维护者报告的宿主验证。三组各执行一次，模型 Token 与端到端模型耗时未知。未公开宿主原始轨迹，不宣称自动触发、独立第三方验收或节省时间的量化效果。
