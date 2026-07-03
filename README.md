# agentdevos Runtime

本仓库当前 `master` 分支实现的是一个面向 agent 协作开发的运行时。它不直接手修样例项目，而是把需求分析、设计、代码阅读、测试生成、开发、验证、审查组织成可持久化的 DAG，并用 FSM 约束每个任务的生命周期。

当前代码包名是 `ai_runtime`，仓库名是 `ai-runtime`。下文统一称为 agentdevos runtime。

## 当前架构

核心模块：

| 模块 | 责任 |
| --- | --- |
| `ai_runtime/runtime.py` | Facade，组装 DAG、调度任务、调用 agent、本地验证、失败处理 |
| `ai_runtime/graph.py` | Task DAG，负责依赖、ready 查询、循环和悬空依赖校验 |
| `ai_runtime/fsm.py` | Task 状态机，禁止非法状态跳转 |
| `ai_runtime/scheduler.py` | 从 DAG 中选取 ready task，并推进 `READY -> DISPATCHED -> RUNNING` |
| `ai_runtime/context.py` | 为 agent 构造上下文，注入需求、设计、read-code 报告、测试摘要和代码索引 |
| `ai_runtime/repository_index.py` | 扫描代码库符号和项目结构，支持 Python、TypeScript、C/C++、CMake |
| `ai_runtime/agent_adapter.py` | 根据任务类型路由到 Claude CLI 或 DeepSeek API |
| `ai_runtime/executor.py` | 本地验证执行器，负责 Python 和 CMake/C++ 验证流程 |
| `ai_runtime/fix_loop.py` | verify 失败后的自动修复循环和停止条件 |
| `ai_runtime/store.py` | 将 task graph 持久化到 `.ai-factory/state/task_graph.json` |
| `ai_runtime/snapshot.py` | 每个任务运行前创建 git checkpoint，支持回滚 |

运行时会在目标 workspace 下写入：

```text
.ai-factory/
  state/task_graph.json
  artifacts/prompts/
  artifacts/snapshots/
  telemetry/
  traces/
```

## Harness Engineering

当前 master 没有一个单独命名为 `harness/` 或 `HarnessEngine` 的目录，所以在文件树里看不到独立的 "harness engineering" 模块。现在的 harness engineering 是一组运行时约束和执行外壳，分布在以下模块中：

| Harness 层 | 当前实现 | 作用 |
| --- | --- | --- |
| Orchestration harness | `AIRuntime`, `TaskGraph`, `Scheduler` | 把 agent 工作拆成 DAG，按依赖顺序运行 |
| State harness | `Task`, `TaskStatus`, `fsm.transition()` | 强制任务只能走合法状态机，不允许跳步 |
| Context harness | `ContextBuilder`, `RepositoryIndex` | 给 agent 注入需求、设计、read-code、测试摘要、真实代码符号 |
| Execution harness | `AgentAdapter` | 隔离 Claude CLI 和 DeepSeek API 调用，统一成 `AgentResult` |
| Verification harness | `ExecutionRunner` | 用本地命令判定生成结果是否真实通过 |
| Recovery harness | `AutoFixLoop`, `check_convergence`, scope policy | verify 失败后自动修复，但受最大重试、同错停止和 scope 限制 |
| Persistence harness | `RuntimeStore` | 持久化 DAG 状态，支持恢复运行 |
| Snapshot harness | `SnapshotManager` | 每个任务运行前做 git checkpoint，支持回滚 |
| Patch harness | `PatchEngine` | 解析 agent 输出的代码块并安全写入文件；当前尚未完整接入主 runtime 流程 |

也就是说，当前 harness engineering 不是业务代码生成本身，而是包住 agent 的工程化控制层。它负责回答这些问题：

- agent 什么时候能运行？
- agent 能看到什么上下文？
- agent 输出如何记录和传递？
- 生成结果用什么本地命令验证？
- 失败后是否允许自动修？
- 修复什么时候必须停止并交给人？
- 任务状态如何持久化？
- 每一步是否有可回滚 checkpoint？

如果后续要把这个概念产品化，可以把这些分散能力收敛成更明确的目录结构：

```text
ai_runtime/harness/
  orchestration.py
  context.py
  verification.py
  recovery.py
  persistence.py
  snapshots.py
  patches.py
```

当前没有这样拆，是因为 P0 代码还保持小模块直接协作；README 里的 "Harness Engineering" 用来说明现有工程外壳在哪里，以及未来应该如何收敛。

## 安装

开发环境：

```bash
python -m pip install -e ".[dev]"
```

如果只运行 runtime，当前项目没有额外运行时依赖；但 DeepSeek 调用需要 `httpx`，测试和质量检查需要 dev 依赖。

## 基本使用

当前没有独立 CLI 入口，直接用 Python API。

最小运行：

```bash
python - <<'PY'
import asyncio
from ai_runtime.runtime import AIRuntime

async def main():
    rt = AIRuntime(
        workspace="/path/to/target/project",
        deepseek_api_key="",
    )
    await rt.submit(
        feature="platform-io",
        requirement_path="requirement.md",
        requirement_text="实现跨平台 IO 适配库",
    )

    while True:
        state = await rt.run_once()
        print(state, rt.status())
        if state in ("done", "blocked", "timeout"):
            break

asyncio.run(main())
PY
```

一次性运行到结束：

```bash
python - <<'PY'
import asyncio
from ai_runtime.runtime import AIRuntime

async def main():
    rt = AIRuntime("/path/to/target/project")
    result = await rt.run_until_done("platform-io")
    print(result)
    print(rt.status())

asyncio.run(main())
PY
```

只跑本地验证：

```bash
python - <<'PY'
import asyncio
from ai_runtime.executor import ExecutionRunner

async def main():
    result = await ExecutionRunner("/path/to/target/project").run_verification()
    print(result.success)
    print(result.command)
    print(result.stdout)
    print(result.stderr)

asyncio.run(main())
PY
```

验证 `agent_test` 这类 CMake/C++ 项目：

```bash
python - <<'PY'
import asyncio
from ai_runtime.executor import ExecutionRunner

async def main():
    result = await ExecutionRunner("agent_test").run_verification()
    print(result.success)
    print(result.command)
    print(result.stdout)

asyncio.run(main())
PY
```

如果 CMake 需要联网下载依赖，使用代理环境启动 Python，让子进程继承代理：

```bash
cmake -E env \
  HTTPS_PROXY=http://172.19.112.1:7890 \
  HTTP_PROXY=http://172.19.112.1:7890 \
  ALL_PROXY=http://172.19.112.1:7890 \
  python - <<'PY'
import asyncio
from ai_runtime.executor import ExecutionRunner

async def main():
    result = await ExecutionRunner("agent_test").run_verification()
    print(result.success)
    print(result.stdout)
    print(result.stderr)

asyncio.run(main())
PY
```

## DAG 流程

后端任务链：

```text
REQ-{FEATURE}
  -> DESIGN-{FEATURE}
  -> READ-{FEATURE}
  -> TEST-{FEATURE}
  -> DEV-{FEATURE}
  -> VERIFY-{FEATURE}
  -> REVIEW-{FEATURE}
```

前端任务链：

```text
DESIGN-{FEATURE}
  -> FE-UI-{FEATURE}
  -> FE-TEST-{FEATURE}
  -> FE-DEV-{FEATURE}
  -> FE-E2E-{FEATURE}
  -> FE-VERIFY-{FEATURE}
```

全栈需求会同时创建后端链和前端链。`CapabilityAnalyzer` 会根据需求来源和关键词判断是 backend、frontend 还是 fullstack。

### 为什么要加 `read-code`

`read-code` 在 `design` 和 `testgen` 之间执行。它负责先读取真实仓库，而不是让后续 agent 只基于需求和设计猜测项目结构。

它会关注：

- 项目结构
- 构建入口
- 测试入口
- 核心符号
- 文档和实际代码的差异
- 缺失生成物
- 占位测试
- C/C++ header/source/linkage 风险
- CMake 引用的文件是否存在

这样做的直接好处是：`testgen` 和 `dev` 在生成前能看到真实代码结构，`verify` 不再依赖 agent 自评，而是用本地命令判定是否通过。

## FSM 状态机

任务状态定义在 `ai_runtime/task.py`，合法跳转定义在 `ai_runtime/fsm.py`。

正常路径：

```text
PENDING -> READY -> DISPATCHED -> RUNNING -> PASSED
```

普通失败：

```text
RUNNING -> FAILED -> HUMAN_REQUIRED
```

verify 失败后的自动修复路径：

```text
RUNNING
  -> FAILED
  -> WAITING_RETRY
  -> FIXING
  -> VERIFYING
  -> PASSED
```

如果修复仍失败：

```text
VERIFYING -> FAILED -> WAITING_RETRY -> FIXING -> VERIFYING
```

如果触发停止条件：

```text
VERIFYING -> HUMAN_REQUIRED
```

其他重要状态：

| 状态 | 含义 |
| --- | --- |
| `TIMED_OUT` | 子进程或 agent 调用超时 |
| `PAUSED` | 暂停，可回到 `READY` |
| `ROLLBACK_PENDING` | 准备回滚 |
| `ROLLING_BACK` | 正在回滚 |
| `BLOCKED` | 阻塞，不能自动继续 |
| `STALE` | 上游变化导致下游过期 |
| `CANCELLED` | 终止态 |

FSM 的好处：

- 禁止跳步，例如 `FAILED -> FIXING` 必须先经过 `WAITING_RETRY`
- 失败原因只在失败状态保留，恢复到 `READY/PASSED` 时清除
- `PASSED` 不能被随意重跑，只能通过 DAG invalidation 变为 `STALE`
- `CANCELLED` 是终止态，不允许再推进

## Agent 和 Markdown 产物

每个任务本质上是一个 agent role。agent 的输出是 Markdown 或代码块，保存在 task 的 `outputs` 中，并持久化到 `.ai-factory/state/task_graph.json`。

| Task type | 默认模型 | 角色 | Markdown/产物 | 下游用途 |
| --- | --- | --- | --- | --- |
| `requirement` | Claude | PM | 结构化需求：功能、API、数据模型、边界、测试重点 | 输入给 `design` |
| `design` | Claude | Architect | 架构、模块拆分、目录结构、数据流、错误处理 | 输入给 `read-code` 和前端设计 |
| `read-code` | Claude | Codebase reviewer | 真实代码审查报告：结构、入口、符号、风险、文档/代码差异 | 注入 `testgen/dev/review` 上下文 |
| `testgen` | DeepSeek | Test engineer | 测试代码块；同时提取 `TestArtifact` | 注入 `dev`，约束实现必须满足测试 |
| `dev` | DeepSeek | Developer | 实现代码块 | 进入本地 verify |
| `verify` | Local | Executor | 本地命令输出，不走 agent | 失败时进入 fix loop |
| `review` | Claude | Reviewer | HIGH/MEDIUM/LOW 问题清单 | 最终质量审查 |
| `docs` | DeepSeek | Technical writer | README/API/deploy 文档 | 文档输出 |
| `ui-design` | Claude | UI designer | 前端组件树、页面布局、状态管理、API 接入点 | 输入前端测试/开发 |
| `component-test` | DeepSeek | Frontend test engineer | Vitest/Testing Library 测试 | 输入前端开发 |
| `page-dev` | DeepSeek | React developer | 页面和组件实现 | 输入 E2E |
| `e2e-test` | DeepSeek | QA engineer | Playwright E2E 测试 | 输入前端 verify |

目标项目常见文档：

```text
requirement.md
design/design.md
analysis.md
decomposition.md
feature_list.json
```

`ContextBuilder` 当前兼容：

```text
docs/requirement.md
docs/design.md
requirement.md
design/design.md
```

## Agent 如何协作

协作规则由 DAG 和上下文传递保证：

1. `requirement` 将自然语言需求变成结构化需求。
2. `design` 基于需求给出架构和模块拆分。
3. `read-code` 基于真实仓库索引检查设计和代码是否一致。
4. `testgen` 同时看到需求、设计、read-code 报告和代码索引，生成更贴近真实项目的测试。
5. `dev` 会拿到 `TestArtifact`，知道哪些测试、API 合约必须通过。
6. `verify` 不问模型，直接跑本地验证命令。
7. `fix_loop` 只在 verify 失败时运行，且受 scope 和 convergence 约束。
8. `review` 在本地验证通过后做最终质量审查。

上下文层级：

```text
Profile context               # 仅前端任务
Requirement
Design
Read-Code report
TestArtifact
Workspace Context
Recent Failures
```

这种协作方式的好处：

- agent 不再只靠 prompt 猜文件名、符号和构建入口
- 测试先约束开发，开发后必须跑本地验证
- 本地验证失败不能被 agent 文本回答覆盖
- 自动修复有最大重试和收敛停止条件
- 每个任务的输入、输出、状态都可追踪

## RepositoryIndex 能看到什么

Python：

- `backend/`
- `app/`
- class/function/async function
- FastAPI-style route
- import
- call graph

Frontend：

- `frontend/src/`
- exported function
- default component
- const
- interface/type

C/C++：

- `include/`
- `src/`
- `tests/`
- `.h/.hpp/.hh/.hxx/.cpp/.cc/.cxx/.c`
- class/struct/enum/function/include

CMake：

- `CMakeLists.txt`
- source-side `*.cmake`
- CMake 引用的源码/头文件/测试文件是否存在
- 忽略 `build/`、`CMakeFiles/`、`_deps/` 生成目录

## 验证流程

Python 项目验证：

```text
python -m pytest tests/ --ignore=tests/test_executor.py -v --tb=short
ruff check .
mypy . --ignore-missing-imports
```

CMake/C++ 项目验证：

```text
static-cpp-checks
cmake -S . -B /tmp/agentdevos-cmake-* -DBUILD_TESTING=ON
cmake --build /tmp/agentdevos-cmake-*
ctest --test-dir /tmp/agentdevos-cmake-* --output-on-failure
```

`static-cpp-checks` 会提前失败：

- CMake 引用不存在的文件
- C++ 测试文件只有 `EXPECT_TRUE(true)` 或等价占位断言

`ctest` 如果输出 `No tests were found`，也会判失败。

如果依赖下载或网络失败，结果会明确提示代理/依赖问题，不会标记为通过。

## 本仓库测试命令

完整测试：

```bash
python -m pytest tests -q
```

Lint：

```bash
ruff check ai_runtime tests
```

类型检查：

```bash
mypy ai_runtime --ignore-missing-imports
```

Executor 自测会真实启动子进程。为了避免递归，`ExecutionRunner.run_pytest()` 默认忽略 `tests/test_executor.py`。

## 设计收益

当前设计解决的是 agent 生成质量的可验证性问题：

- DAG 让任务边界清晰，任一阶段失败都能定位
- FSM 防止非法状态和隐藏跳步
- RepositoryIndex 让 agent 基于真实代码生成
- read-code 让实现前先做代码审查
- verify 本地执行，避免模型自评
- C++/CMake 门禁能发现缺测试、缺文件、占位测试、ctest 未注册
- FixLoop 有停止条件，避免无限修复
- Store/Snapshot 让任务状态和运行前 checkpoint 可追踪

## 当前限制

- 还没有正式 CLI，当前以 Python API 使用。
- `PatchEngine` 已能解析 agent 输出代码块，但 runtime 里还没有完整接上自动应用补丁的产品化闭环。
- `read-code` 报告当前保存在 task output 和运行时内存映射中，还没有单独落为 `read-code.md`。
- 前端 verify 当前复用 `verify` 类型，后续可拆出更细的 frontend verification runner。
