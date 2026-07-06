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
| Patch harness | `PatchEngine` | 解析 agent 输出的代码块，先预览和 scope 校验，再原子写入文件 |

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

## 自动落盘闭环

生成型 agent 现在必须返回带文件路径的 fenced code block。Runtime 会自动执行：

```text
agent output
  -> PatchEngine.preview()
  -> scope 校验
  -> PatchEngine.extract_and_apply()
  -> AgentResult.files_changed
  -> RepositoryIndex rescan
  -> verify
  -> fix_loop
  -> fix patch apply
  -> verify again
```

会自动落盘的任务：

```text
testgen
dev
component-test
page-dev
e2e-test
docs
```

不会自动落盘的任务：

```text
requirement
design
read-code
review
```

这些任务不会写入目标项目源码，但 `requirement/design/read-code/ui-design` 会写入上下文 artifact：

```text
.ai-factory/artifacts/context/<module>/submitted-requirement.md
.ai-factory/artifacts/context/<module>/requirement.md
.ai-factory/artifacts/context/<module>/design.md
.ai-factory/artifacts/context/<module>/read-code.md
.ai-factory/artifacts/context/<module>/ui-design.md
```

后续 agent 会读取这些 artifact 形成 `Upstream Agent Artifacts` 上下文块。这样 REQ agent 的结构化需求能被 DESIGN 看到，DESIGN 的架构输出能被 READ/TEST/DEV 看到，重启后也能从 `.ai-factory` 恢复关键上下文。

支持的代码块格式：

````markdown
```python:backend/app/user/service.py
...complete file content...
```

```cpp:src/io.cpp
...complete file content...
```

```hpp:include/platform_io/io.hpp
...complete file content...
```

```cmake:CMakeLists.txt
...complete file content...
```

```tsx:frontend/src/pages/Home.tsx
...complete file content...
```
````

如果生成型任务只返回解释文字、没有文件 patch，任务会失败，不能被标记为通过。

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

## Provider 和 Skill 宿主模式

`AgentAdapter` 现在支持 provider-neutral 路由。默认行为保持兼容：

```text
requirement/design/read-code/review -> claude
testgen/dev/docs                    -> deepseek
verify                              -> local
```

也就是说，不改构造参数时，旧的 Claude CLI + DeepSeek API 自动调用方式仍然可用。

如果把 agentdevos 封装成 Codex、Reasonix 或其他宿主 agent 的 skill，可以显式使用 host 模式：

```python
from ai_runtime.agent_adapter import AgentAdapter, AgentRequest, AgentResult
from ai_runtime.runtime import AIRuntime

async def host_handler(request: AgentRequest) -> AgentResult:
    # 由 skill 的宿主层把 request.prompt / request.context 交给当前 AI agent，
    # 再把宿主 agent 产出的 markdown 或代码块封装成 AgentResult。
    output = await run_current_host_agent(request)
    return AgentResult(
        success=True,
        output=output,
        files_changed=[],
        tokens_used=0,
        model="host",
    )

rt = AIRuntime(
    workspace="/path/to/project",
    agent_adapter=AgentAdapter.host_mode(host_handler=host_handler),
)
```

host 模式下，下列 agent 任务都会路由给注入的 `host_handler`：

```text
requirement
design
read-code
testgen
dev
docs
review
ui-design
component-test
page-dev
e2e-test
```

`verify` 仍然是 local task，不经过 host agent；它继续由 `ExecutionRunner` 跑本地验证命令。

Python runtime 本身不会假装能直接调用“当前 Codex/Reasonix 大脑”；它只提供 `AgentRequest` 边界。宿主 skill 负责把这个请求交给当前 AI agent，再把输出交还 runtime。`AgentRequest.metadata` 会带上 `task_id`、`module`、`allowed_patterns`、`code_producing`、`attempt` 和 `retry_count`，方便宿主 skill 做 UI 展示、权限确认、日志追踪和工具调用约束。

无论 provider 是 host、Claude CLI 还是 DeepSeek，下面这些工程闭环保持不变：

- `ContextBuilder` 注入需求、设计、read-code、测试摘要和真实代码索引
- `PatchEngine` 解析带路径的代码块并落盘
- scope 校验阻止越界改文件
- `TestArtifact` 从真实测试文件反扫并注入 DEV
- `ExecutionRunner` 本地验证，不依赖模型自评
- `AutoFixLoop` 在 verify 失败后按重试和收敛规则修复
- `.ai-factory` 记录状态、上下文产物、prompt、snapshot、trace

## DeepSeek 模型配置

DeepSeek 调用由 `AgentAdapter` 统一处理。默认配置：

```text
model: deepseek-v4-flash
temperature: 0.2
max_tokens: 65536
```

未显式指定模型时，agentdevos 会做一次本地、确定性的复杂度路由：

| 场景 | 模型 | 输出上限 |
| --- | --- | --- |
| 简单 `testgen/dev/page-dev`，上下文短，改动集中 | `deepseek-v4-flash` | `65536` |
| C++/CMake、链接错误、多模块、长上下文、安全/并发/迁移类复杂生成 | `deepseek-v4-pro` | 至少 `131072` |

这个分类不依赖模型自评，而是由 `AgentAdapter.resolve_deepseek_settings()` 根据 task type 和上下文信号判断。当前强信号包括：

- `CMakeLists.txt`
- `.cpp/.cc/.cxx/.hpp/.hh/.hxx`
- `linkage`、`undefined reference`
- `concurrency/thread`
- `security/auth/migration`
- `multi-module/multiple modules`
- 上下文长度达到复杂任务阈值

如果你明确配置了模型，自动分类会关闭，完全使用你的配置。

可以通过构造参数覆盖：

```python
from ai_runtime.agent_adapter import AgentAdapter

adapter = AgentAdapter(
    deepseek_api_key="...",
    deepseek_model="deepseek-v4-pro",
    deepseek_temperature=0.1,
    deepseek_max_tokens=131072,
)
```

也可以通过环境变量覆盖：

```bash
export AGENTDEVOS_DEEPSEEK_MODEL=deepseek-v4-pro
export AGENTDEVOS_DEEPSEEK_TEMPERATURE=0.1
export AGENTDEVOS_DEEPSEEK_MAX_TOKENS=131072
```

`max_tokens` 可以提高，但不能设置成真正无限。模型有上下文长度和输出长度上限；不传 `max_tokens` 也只是使用服务默认值，不等于无限。工程上建议按任务复杂度配置上限，避免一次生成过大导致成本、延迟和重试风险失控。

前端代码生成同样走 DeepSeek。差别是前端任务会先注入 profile context，例如 `profiles/linear-enterprise` 里的风格、组件、测试偏好，让 `component-test/page-dev/e2e-test` 在统一 UI 风格下生成代码。后续如果引入外部 skills，建议把它们沉淀成 profile 或 prompt 片段，而不是让每次任务临时联网找风格。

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
| `testgen` | DeepSeek flash/pro | Test engineer | 测试代码块；同时提取 `TestArtifact` | 注入 `dev`，约束实现必须满足测试 |
| `dev` | DeepSeek flash/pro | Developer | 实现代码块 | 进入本地 verify |
| `verify` | Local | Executor | 本地命令输出，不走 agent | 失败时进入 fix loop |
| `review` | Claude | Reviewer | HIGH/MEDIUM/LOW 问题清单 | 最终质量审查 |
| `docs` | DeepSeek | Technical writer | README/API/deploy 文档 | 文档输出 |
| `ui-design` | Claude | UI designer | 前端组件树、页面布局、状态管理、API 接入点 | 输入前端测试/开发 |
| `component-test` | DeepSeek flash/pro | Frontend test engineer | Vitest/Testing Library 测试 | 输入前端开发 |
| `page-dev` | DeepSeek flash/pro | React developer | 页面和组件实现 | 输入 E2E |
| `e2e-test` | DeepSeek flash/pro | QA engineer | Playwright E2E 测试 | 输入前端 verify |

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
2. Runtime 把 REQ 输出写入 `.ai-factory/artifacts/context/<module>/requirement.md`，并注入 DESIGN 上下文。
3. `design` 基于提交需求、磁盘需求文档、REQ 产物给出架构和模块拆分；输出同样写入 context artifact。
4. `read-code` 基于真实仓库索引检查设计和代码是否一致。
5. `testgen` 同时看到需求、设计、read-code 报告和代码索引，生成更贴近真实项目的测试，并把测试文件写入磁盘。
6. Runtime 从实际落盘的测试文件反扫 `TestArtifact`，包括测试路径、测试函数、API 合约和测试文件内容片段。
7. `dev` 会拿到真实测试文件内容，不再只靠测试函数名反推断言。
8. `PatchEngine` 自动把 `testgen/dev/page-dev` 等任务输出的代码块落盘。
9. `verify` 不问模型，直接跑本地验证命令。
10. `fix_loop` 只在 verify 失败时运行，且受 scope 和 convergence 约束；修复输出也必须是可落盘 patch。
11. `review` 在本地验证通过后做最终质量审查。

上下文层级：

```text
Profile context               # 仅前端任务
Submitted Requirement         # runtime.submit(requirement_text=...)
Requirement
Design
Upstream Agent Artifacts      # REQ/DESIGN/UI-DESIGN agent 输出
Read-Code report
TestArtifact                  # 从实际落盘测试文件反扫
Workspace Context
Recent Failures
```

这种协作方式的好处：

- agent 不再只靠 prompt 猜文件名、符号和构建入口
- 上游 agent 产物不再只停留在 task JSON；关键 Markdown artifact 会落到 `.ai-factory/artifacts/context`
- agent 不能只输出解释文字冒充实现；生成型任务必须返回可应用文件 patch
- DEV 看到的是真实测试文件内容，不只是测试函数名列表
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
- PatchEngine 让生成代码必须真正写入工作区，不能停留在文本回答
- Context artifact 让 REQ/DESIGN/UI-DESIGN 产物进入下游上下文，避免 agent 链路信息断层
- TestArtifact 从磁盘测试文件反扫，让 verify 面对的是本轮生成的测试和实现
- verify 本地执行，避免模型自评
- C++/CMake 门禁能发现缺测试、缺文件、占位测试、ctest 未注册
- FixLoop 有停止条件，避免无限修复
- Store/Snapshot 让任务状态和运行前 checkpoint 可追踪

## 当前限制

- 还没有正式 CLI，当前以 Python API 使用。
- `read-code` 报告会落为 `.ai-factory/artifacts/context/<module>/read-code.md`，但还没有独立的用户级报告命令。
- 前端 verify 当前复用 `verify` 类型，后续可拆出更细的 frontend verification runner。
