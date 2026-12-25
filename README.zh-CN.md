# TaskReady

[![Release](https://img.shields.io/github/v/release/xuan885699-cmyk/taskready)](https://github.com/xuan885699-cmyk/taskready/releases/tag/v0.1.0)
[![Tests](https://github.com/xuan885699-cmyk/taskready/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/xuan885699-cmyk/taskready/actions/workflows/test.yml)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue)](#安装方法项目级)
[![MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

[English Documentation (README.md)](README.md)

**TaskReady** 是一个轻量的 Agent Skill（`taskready`）与零第三方依赖的 Python 3.9+ 前置检查器：在 AI 代理接受复杂执行任务后、进入正式生产前，用任务相关的最小安全探针核实**当前会话**是否真的具备所需的可读输入、可写输出目录、可发现命令、实际功能执行能力与明确人工授权，输出可追溯、脱敏的 Markdown 就绪报告并保留本地检查器的 JSON 结果。

**不要让 AI 自以为准备好了，让它先提供证据。**

[快速示例](#快速示例本地检查器) · [验证证据](docs/verification.md) · [正式发布 v0.1.0](https://github.com/xuan885699-cmyk/taskready/releases/tag/v0.1.0)

项目源于 KX Studio 搭建多步骤 AI 自动化工作流时遇到的真实问题：工具已安装或账号已登录，并不代表当前会话可以完成指定操作。TaskReady 将预检变成可复现的工作流程，不承诺替代权限控制或保证生产任务成功。

## 解决什么痛点？

在多步骤自动化代理任务中，常见误判包括：

- 工具已安装 ≠ 当前会话可发现 ≠ 能完成该具体任务；
- 账号已登录 ≠ 当前 AI 会话拥有权限；
- 文件路径存在 ≠ 实际可读取的普通文件；
- 目录存在 ≠ 可安全写入；
- AI 的口头承诺 ≠ 可复现的验收证据。

TaskReady 将“确定性的本地工作区检查（Python 脚本）”与“宿主原生能力/任务功能检查（当前会话直接观测）”清晰分离，防止未经验证的关键环节被误判为 `PASS`。

### 工作原理

```mermaid
flowchart TD
    A["任务 + 清单"] --> B["本地文件 / 目录 / 命令检查"]
    B --> C["当前宿主验证实际功能和授权"]
    C --> D{"必需项的状态"}
    D -->|"存在失败"| E["BLOCKED：停止"]
    D -->|"尚未实测或待授权"| F["NEEDS_ACTION：补足条件"]
    D -->|"全部通过"| G["READY：仅代表本次预检通过"]
```

### V0.1.0 功能边界

**包含：**
- 唯一标准 Skill 目录：`.agents/skills/taskready/`（`SKILL.md`、`scripts/taskready.py`、`references/check-contract.md`）。
- 仅使用 Python 3.9+ 标准库的确定性本地检查脚本。
- 任务级宿主原生工具/功能探针与人工授权交接工作流。
- 可复现的 `unittest` 测试套件（`tests/test_taskready.py`）与合成示例清单（`examples/`）。

**明确不做：**
- 网页 UI、MCP 服务端、云服务、数据库、数据采集、收费系统；
- 账号管理、自动登录、读取凭据或跨代理远程控制；
- 自动安装依赖、自动创建未授权目录、修改系统/宿主权限或绕过审批；
- 正式生产任务执行器（TaskReady 仅负责前置就绪检查）。

## 安装方法（项目级）

**首次安装**时，将仓库中唯一的 Skill 目录 `.agents/skills/taskready` 复制到目标项目的 `.agents/skills/` 目录：

```sh
git clone https://github.com/xuan885699-cmyk/taskready.git
cd taskready
mkdir -p /path/to/your-project/.agents/skills
cp -R .agents/skills/taskready /path/to/your-project/.agents/skills/taskready
```

> 若目标目录 `/path/to/your-project/.agents/skills/taskready` 已存在，请先删除旧目录再执行 `cp -R`，避免产生嵌套的 `taskready/taskready/` 目录。

### 平台适配与当前验证状态

TaskReady 遵循 [Agent Skills 开放规范](https://agentskills.io/specification)，采用标准项目级路径 `.agents/skills/taskready/SKILL.md`。

| 组件 / 宿主 | 调用约定 | 当前验证状态（v0.1.0 / 发布后 main） |
|---|---|---|
| 本地 Python 检查器（`scripts/taskready.py`） | `python3 "<skill-root>/scripts/taskready.py" ...` | macOS arm64 / Python 3.9.6 本地 31/31 通过；另见 Linux CI 及[验证证据](docs/verification.md)。 |
| Antigravity（项目工作区） | `/taskready` 或匹配任务前置检查需求的自然语言 | 创始人报告原生识别、显式调用、READY 与纯文本逆向测试通过；未归档原始会话轨迹。 |
| Codex（项目工作区） | `$taskready` 或匹配任务前置检查需求的自然语言 | 创始人报告原生识别、显式调用、READY 与纯文本逆向测试通过；未归档原始会话轨迹。 |
| GitHub Actions CI（`.github/workflows/test.yml`） | Push / PR 自动测试 | Ubuntu 24.04，Python 3.9 / 3.11 / 3.12 全部通过（[公开 CI #2](https://github.com/xuan885699-cmyk/taskready/actions/runs/51747007182)；发布后 main 修复，原标签未移动）。 |

> 以上严格区分已实测项与待验证项，未实测平台不提前宣称兼容。

### 在 AI 宿主中使用

在目标项目中安装 Skill 后开启新的项目会话，选择 Codex 的 `$taskready` 或 Antigravity 的 `/taskready`，要求检查任务清单，并仅执行得到授权的最小功能探针。若宿主未发现 Skill，记录为未验证，不以手动读取脚本冒充原生调用。原生自动触发行为仍需进一步独立验证。

## 快速示例（本地检查器）

以下示例使用独立的临时工作区，不会改动仓库目录。

### 1. 准备干净的合成工作区

```sh
TMP_WS="$(mktemp -d)"
mkdir -p "$TMP_WS/fixtures" "$TMP_WS/out"
printf 'hello taskready\n' > "$TMP_WS/fixtures/sample.txt"
```

### 2. 示例：`READY`（退出码 `0`）

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/ready.json
echo "exit=$?"
```

所有本地必需项（`file_readable`、`directory_exists`、`directory_write_probe`、`command_discoverable`）均通过，输出 `"local_verdict": "READY"`，退出码 `0`。

### 3. 示例：`BLOCKED`（退出码 `1`）

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/blocked.json
echo "exit=$?"
```

必需输入文件、输出目录或外部命令缺失时，TaskReady 不会自动创建目录或安装工具，直接输出 `"local_verdict": "BLOCKED"`，退出码 `1`。

### 4. 示例：`NEEDS_ACTION`——为何“命令可发现”不等于“功能可用”（退出码 `2`）

```sh
python3 .agents/skills/taskready/scripts/taskready.py \
  --workspace "$TMP_WS" \
  --manifest examples/needs-action.json
echo "exit=$?"
```

尽管 `python3` 可在 `PATH` 中发现（`PASS`），但 `examples/needs-action.json` 明确包含两项必需的 `host_native_or_functional` 检查：
- `functional-smoke`（`NOT_TESTED`）：`shutil.which` 找到命令入口，不能证明具体任务执行、参数、编解码或运行时权限正常；
- `external-action-approval`（`NEEDS_APPROVAL`）：外部写入或发布操作必须先取得用户明确授权。

因此本地检查器返回退出码 `2`（`NEEDS_ACTION`）。在宿主会话调用 Skill 时，代理仅在当前会话执行被授权的最小无损功能探针，对未授权外部动作保持 `NEEDS_APPROVAL`，并输出最终 Markdown 就绪报告。

### 5. 清理临时工作区

```sh
rm -rf "$TMP_WS"
```

## 脚本入口、清单合同与状态模型

### 运行入口

- Python 最低版本：**Python 3.9+**（仅标准库）。
- 调用方式：

```sh
python3 "<skill-root>/scripts/taskready.py" --workspace "<authorized-workspace>" --manifest "<manifest.json>"
```

- `stdout`：确定性 UTF-8 JSON（发生错误时仍输出合法 JSON）。
- `stderr`：简短脱敏诊断信息，不含堆栈泄露或敏感内容。

### 冻结的 5 种检查类型（`schema_version = 1`）

完整字段规则见 [.agents/skills/taskready/references/check-contract.md](.agents/skills/taskready/references/check-contract.md)。

| 检查类型 | 作用 | 范围限制 |
|---|---|---|
| `file_readable` | 核实工作区内普通文件存在且可实际打开读取（抽样最多 64 字节，不输出内容） | 不校验文件业务语义 |
| `directory_exists` | 核实工作区内目标目录存在 | 不证明目录可写 |
| `directory_write_probe` | 在 POSIX 下经由 `dir_fd` 使用 `O_CREAT \| O_EXCL \| O_NOFOLLOW` 原子创建唯一临时文件（其他平台回退 `mkstemp`），写入并回读合成字节，仅删除自己创建的临时文件 | 不自动创建缺失目录；不覆盖原文件；清理失败必须报错 |
| `command_discoverable` | 使用 `shutil.which` 检查 `PATH` 中命令入口，不执行命令 | 仅证明可发现，不证明功能可用 |
| `host_native_or_functional` | 声明需在当前宿主会话验证的原生工具、功能探针或人工授权项 | 本地脚本仅返回 `NOT_TESTED` 或 `NEEDS_APPROVAL` |

### 状态与退出码

- 单项状态：`PASS`、`FAIL`、`NOT_TESTED`、`NEEDS_APPROVAL`。
- 总状态优先级：**`BLOCKED` > `NEEDS_ACTION` > `READY`**。
- 可选项失败写入 `warnings`，绝不吞掉必需项错误。

| 退出码 | `local_verdict` | 含义 |
|---|---|---|
| `0` | `READY` | 本地清单中所有必需检查均通过 |
| `1` | `BLOCKED` | 至少一项必需检查失败 |
| `2` | `NEEDS_ACTION` | 无必需失败，但至少一项必需检查为 `NOT_TESTED` 或 `NEEDS_APPROVAL` |
| `3` | `ERROR` | CLI 参数错误、清单格式无效、安全边界拒绝或运行异常 |

## 工作原理与明确局限

1. **指导工作流，而非宿主强制拦截器：** Skill 依赖兼容代理读取并遵循规则，不能替代宿主或操作系统的权限控制。
2. **脚本无法替宿主证明授权：** `taskready.py` 刻意不读取宿主工具列表、登录状态或外部账号权限。
3. **结果仅对测试范围与测试时点有效：** 前置检测通过不保证后续正式生产不会因权限、文件、额度或网络变化而失败。
4. **并发边界：** 不对不可信并发文件修改承诺操作系统级事务隔离。

## 安全、各操作系统防护能力与隐私边界

### 各操作系统下的路径防护与剩余限制

- **显式 `--manifest` 与 `--workspace` 边界**：`--manifest` 是调用方显式传入的清单文件路径，**可以位于 `--workspace` 之外**（例如使用 `--workspace "$TMP_WS" --manifest examples/ready.json`）；清单中声明的所有本地文件/目录检查均严格限定在 `--workspace` 内。
- **支持 `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` 的 POSIX 平台（macOS / Linux）**：`taskready.py` 打开工作区根目录描述符（`ws_fd`），逐级以 `O_NOFOLLOW` 遍历路径组件，对工作区内符号链接通过 `readlink` 重新锚定回 `ws_fd` 内校验，并经由 `dir_fd` 执行文件读取及临时写探针的原子创建（`O_CREAT | O_EXCL | O_NOFOLLOW`）、回读与删除（输出 `path_containment_mode: "posix_dir_fd_nofollow"`）。该机制在用户态缓解路径组件被并发替换为越界符号链接的 TOCTOU 竞态。
- **Windows 或不支持 `dir_fd` + `O_NOFOLLOW` 的平台**：回退至规范化 `realpath` + `commonpath` 边界检查（`path_containment_mode: "realpath_fallback"`），**不提供**描述符锚定的 TOCTOU 缓解能力；Windows 符号链接/目录联接行为在 V0.1.0 中尚未实测。
- **所有操作系统的剩余限制**：TaskReady 是用户态前置检查工具，**不是**操作系统或内核级权限沙箱。在缺少内核级隔离（如 Linux `openat2(RESOLVE_BENEATH)` 或宿主/容器沙箱）的情况下，同用户并发进程在目录描述符打开后将该目录重命名移出工作区，或并发修改文件/权限，仍超出用户态 Python 的隔离边界；真实权限隔离仍依赖宿主与操作系统。
- **拒绝项（退出码 `3`，工作区外零读写）**：绝对路径、`~` 路径、`..` 路径穿越、反斜杠、控制字符、指向工作区外的符号链接（含相对越界与悬空符号链接），以及含 shell 元字符的命令名。
- **零任意执行 / 零联网**：零联网请求、零 `eval`/`exec`、零 `shell=True`、不执行清单中的任何外部命令。

### 隐私保护与脱敏适用范围

- **检查器绝不输出的内容**：解析后的宿主机 `--workspace` 绝对路径、`--manifest` 路径、`shutil.which` 定位路径、文件正文、密钥、环境变量值、OAuth token、Cookie 或用户主目录；被拒绝的越界路径与非法 ID 亦不会回显到错误输出。
- **按设计会进入输出的字段**：`task_id`、`goal`、`description`、`action_needed` 以及工作区内的相对 `path` 会按设计出现在 JSON 输出与 Markdown 报告中。
- **纵深脱敏与调用方责任**：`taskready.py` 严格拒绝包含路径/敏感特征的 `task_id` 和检查项 `id`（退出码 `3`），并对 `goal` / `description` / `action_needed` 中常见的 POSIX/Windows 绝对路径、`file://` URI、URL 查询参数/认证段及常见密钥格式执行自动脱敏并发出警告。但正则脱敏无法保证覆盖所有自定义隐私信息（如相对文件名中的个人姓名或项目代号），**调用方仍须在生成清单前自行脱敏所有字段与文件名**。
- 全部示例和测试均使用人工合成的无隐私数据。

## 运行测试与参与贡献

在仓库根目录执行标准库单元测试：

```sh
python3 -m unittest discover -s tests -v
```

### 反馈问题与贡献

提交 Issue 或 Pull Request 时请提供：
- 操作系统、CPU 架构与 `python3 --version`
- 宿主代理名称与版本（若涉及 Skill 行为）
- 脱敏后的最小复现清单、命令及退出码（切勿包含私有路径、凭据或用户文件）
- 预期结果与实际结果

所有贡献需保持零第三方依赖、不自动修改环境/安装依赖、不读取凭据并附带完整 `unittest` 覆盖。

## 许可证与维护者

采用 [MIT License](LICENSE)。

- 版权署名为 Copyright (c) 2026 KX Studio。
