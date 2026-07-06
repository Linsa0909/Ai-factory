"""AIRuntime: Facade that wires all components. NO business logic."""

import inspect
import re
from pathlib import Path

from ai_runtime.task import Task, TaskStatus
from ai_runtime.event import Event, EventType, EventBus
from ai_runtime.graph import TaskGraph
from ai_runtime.scheduler import Scheduler
from ai_runtime.store import RuntimeStore
from ai_runtime.snapshot import SnapshotManager
from ai_runtime.context import ContextBuilder
from ai_runtime.agent_adapter import AgentAdapter, AgentResult
from ai_runtime.executor import ExecutionRunner
from ai_runtime.fix_loop import AutoFixLoop, FixLoopConvergence
from ai_runtime.patch_engine import PatchApplyError, PatchEngine
from ai_runtime.capability_analyzer import CapabilityAnalyzer, DevelopmentPlan
from ai_runtime.component_registry import ComponentRegistry
from ai_runtime.repository_index import RepositoryIndex
from ai_runtime.artifact import TestArtifact
from ai_runtime.fsm import transition
from ai_runtime.scope import validate_patch_scope


CODE_PRODUCING_TASKS = {
    "testgen", "dev", "component-test", "page-dev", "e2e-test", "docs",
}

CONTEXT_PRODUCING_TASKS = {"requirement", "design", "ui-design"}
CONTEXT_ARTIFACT_ORDER = ("requirement", "design", "ui-design")

DEFAULT_FORBIDDEN_PATTERNS = [
    ".git/*",
    ".ai-factory/*",
    "profiles/*",
    "build/*",
    ".codegraph/*",
]


PROMPTS: dict[str, str] = {
    "requirement": "You are a senior PM. Convert the feature into structured requirements: # Feature # Functional Requirements # API Design # Data Model # Edge Cases # Test Focus. Output markdown.",
    "design": "You are a senior architect. Based on requirements, generate: # Architecture # Module Breakdown # Directory Structure # Data Flow # DB Schema # Error Handling. Output markdown.",
    "read-code": (
        "You are a senior codebase reviewer. Read the real repository context before implementation. "
        "Report: project structure, build entrypoints, test entrypoints, core symbols, mismatches between "
        "docs/design and code, missing generated files, placeholder tests, and verification risks. "
        "For C/C++ projects, pay special attention to CMake file references, header/source linkage, "
        "optional build flags, and whether tests are real. Output markdown."
    ),
    "testgen": (
        "You are a senior test engineer. Generate tests for the real project type shown in context. "
        "For Python/FastAPI, use pytest/httpx when appropriate. For CMake/C++, use GoogleTest and "
        "make sure CMake can discover the test file. For frontend, use Vitest + Testing Library.\n\n"
        "OUTPUT REQUIREMENTS:\n"
        "1. Include a short Patch Manifest listing files to create or modify.\n"
        "2. Output every file as a fenced code block with a file path, for example:\n"
        "```python:tests/test_feature.py\n...complete file content...\n```\n"
        "or:\n"
        "```cpp:tests/test_feature.cpp\n...complete file content...\n```\n"
        "3. Do not return prose-only answers. If no file patch is needed, explain why explicitly."
    ),
    "dev": (
        "You are a senior implementation engineer. Implement the feature in the real project type "
        "shown by the repository context. Use existing symbols and files; do not invent paths that "
        "conflict with the project tree. Do NOT modify test files.\n\n"
        "OUTPUT REQUIREMENTS:\n"
        "1. Include a short Patch Manifest listing files to create or modify.\n"
        "2. Output every changed file as a complete fenced code block with a file path:\n"
        "```python:backend/app/{module}/file.py\n...complete file content...\n```\n"
        "```cpp:src/file.cpp\n...complete file content...\n```\n"
        "```hpp:include/project/file.hpp\n...complete file content...\n```\n"
        "3. Return complete file contents, not diffs."
    ),
    "review": "You are a strict code reviewer. Check: null safety, concurrency, injection, resource leaks, duplicates, circular deps, edge cases, missing tests, perf, SOLID. Output markdown with HIGH/MEDIUM/LOW per issue.",
    "docs": "You are a technical writer. Generate: README.md, API docs, deploy guide. Output markdown.",
    # Frontend tasks
    "ui-design": "You are a senior UI designer. Based on the prototype and requirements, design the frontend component tree: # Component Hierarchy # Page Layout # State Management # API Integration Points. Output markdown.",
    "component-test": (
        "You are a senior frontend test engineer. Generate frontend tests. "
        "Use Vitest + Testing Library. Test: rendering, user interaction, API mock, error states. "
        "Follow the injected design profile and available components.\n\n"
        "OUTPUT FORMAT: ```tsx:frontend/src/__tests__/Component.test.tsx\n...complete test file...\n```"
    ),
    "page-dev": (
        "You are a senior React developer. Implement frontend pages based on the prototype. "
        "You MUST follow the DESIGN PROFILE and use the AVAILABLE COMPONENTS injected in the "
        "context — do NOT recreate Button, Card, Input, or any listed component. Only create "
        "NEW components for business-specific UI. Wrap every page in PageShell. Keep visual style "
        "consistent with the local profile; do not invent a new visual language.\n\n"
        "OUTPUT FORMAT: ```tsx:frontend/src/pages/PageName.tsx\n...complete file content...\n```"
    ),
    "e2e-test": (
        "You are a QA engineer. Generate Playwright E2E tests. "
        "Test: full user flow, API integration, error handling.\n\n"
        "OUTPUT FORMAT: ```typescript:tests/e2e/feature.spec.ts\n...complete test file...\n```"
    ),
}


class AIRuntime:
    """Facade: wires components, exposes submit/status/run_once. No business logic."""

    def __init__(self, workspace: str, deepseek_api_key: str = "",
                 profile: str = "", profiles_dir: str = "",
                 agent_adapter: AgentAdapter | None = None) -> None:
        self.workspace = Path(workspace)
        self.store = RuntimeStore(workspace)
        self.graph = TaskGraph()
        self.scheduler = Scheduler(self.graph)
        self.snapshots = SnapshotManager(workspace)
        pd = profiles_dir or str(Path(__file__).parent.parent / "profiles")

        # P0: RepositoryIndex — scan existing codebase so Agents see real symbols
        self.repo_index = RepositoryIndex()
        self.repo_index.scan(str(self.workspace))

        self.context_builder = ContextBuilder(
            workspace, profiles_dir=pd, repo_index=self.repo_index,
        )
        self.adapter = agent_adapter or AgentAdapter(deepseek_api_key=deepseek_api_key)
        self.executor = ExecutionRunner(workspace)
        self.patcher = PatchEngine(workspace)
        self.fix_loop = AutoFixLoop(self.adapter, self.executor, self.patcher)
        self.event_bus = EventBus()
        self.analyzer = CapabilityAnalyzer()
        self.registry = ComponentRegistry(pd)
        self._plan: DevelopmentPlan | None = None
        self._profile = profile

        # P0: TEST → DEV artifact passthrough (module → TestArtifact)
        self._test_artifacts: dict[str, TestArtifact] = {}
        self._read_code_reports: dict[str, str] = {}
        self._submitted_requirements: dict[str, str] = {}
        self._context_artifacts: dict[str, dict[str, str]] = {}
        self._load_context_artifacts_from_disk()

        for task in self.store.load_graph():
            self.graph.add(task)
            self._hydrate_context_artifacts_from_task(task)

    def analyze(self, requirement_path: str, requirement_text: str) -> DevelopmentPlan:
        """Analyze requirement and return development plan."""
        self._plan = self.analyzer.analyze(requirement_path, requirement_text)
        return self._plan

    def _make_backend_tasks(self, feature: str) -> list[Task]:
        fid = feature.upper().replace("-", "_")
        return [
            Task(id=f"REQ-{fid}", type="requirement", module=feature, model="claude"),
            Task(id=f"DESIGN-{fid}", type="design", depends_on=[f"REQ-{fid}"], model="claude"),
            Task(id=f"READ-{fid}", type="read-code", module=feature, depends_on=[f"DESIGN-{fid}"], model="claude"),
            Task(id=f"TEST-{fid}", type="testgen", module=feature, depends_on=[f"READ-{fid}"], model="deepseek"),
            Task(id=f"DEV-{fid}", type="dev", module=feature, depends_on=[f"TEST-{fid}"], model="deepseek"),
            Task(id=f"VERIFY-{fid}", type="verify", module=feature, depends_on=[f"DEV-{fid}"], model="local"),
            Task(id=f"REVIEW-{fid}", type="review", module=feature, depends_on=[f"VERIFY-{fid}"], model="claude"),
        ]

    def _make_frontend_tasks(self, feature: str) -> list[Task]:
        fid = feature.upper().replace("-", "_")
        return [
            Task(id=f"FE-UI-{fid}", type="ui-design", module=feature, model="claude",
                 depends_on=[f"DESIGN-{fid}"]),
            Task(id=f"FE-TEST-{fid}", type="component-test", module=feature, model="deepseek",
                 depends_on=[f"FE-UI-{fid}"]),
            Task(id=f"FE-DEV-{fid}", type="page-dev", module=feature, model="deepseek",
                 depends_on=[f"FE-TEST-{fid}"]),
            Task(id=f"FE-E2E-{fid}", type="e2e-test", module=feature, model="deepseek",
                 depends_on=[f"FE-DEV-{fid}"]),
            Task(id=f"FE-VERIFY-{fid}", type="verify", module=feature, model="deepseek",
                 depends_on=[f"FE-E2E-{fid}"]),
        ]

    async def submit(self, feature: str, requirement_path: str = "", requirement_text: str = "") -> str:
        # Analyze requirement type
        plan = self.analyze(requirement_path, requirement_text)
        submitted_requirement = self._submitted_requirement_from_inputs(
            requirement_path=requirement_path,
            requirement_text=requirement_text,
        )
        if submitted_requirement:
            self._submitted_requirements[feature] = submitted_requirement
            self._write_context_artifact(
                module=feature,
                artifact_name="submitted-requirement",
                content=submitted_requirement,
            )

        # On FULLSTACK: deploy profile components to workspace
        if plan.need_frontend and self._profile:
            self.registry.deploy_to_project(self._profile, str(self.workspace))
            self.registry.deploy_screenshots(self._profile, str(self.workspace))

        # Build DAG(s)
        backend_tasks = self._make_backend_tasks(feature) if plan.need_backend else []
        frontend_tasks = self._make_frontend_tasks(feature) if plan.need_frontend else []

        for t in backend_tasks + frontend_tasks:
            self.graph.add(t)
        self.graph.validate()
        self._mark_ready_tasks()
        self.store.save_graph(self.graph.all_tasks())
        return feature

    async def run_once(self) -> str:
        task = self.scheduler.next_ready()
        if task is None:
            return "done" if self.scheduler.is_done() else "blocked"

        self.scheduler.dispatch(task)
        await self.event_bus.emit(Event(type=EventType.TASK_STARTED, task_id=task.id))

        states = {t.id: t.status.value for t in self.graph.all_tasks()}
        task.snapshot_before = self.snapshots.create(task.id, "before_run", states)

        try:
            result = await self._execute_task(task)
            if result.success:
                self.scheduler.mark_passed(task)
                self._mark_ready_tasks()
                await self.event_bus.emit(Event(type=EventType.TASK_PASSED, task_id=task.id))
            else:
                await self._handle_failure(task, result)
        except FixLoopConvergence as e:
            self.scheduler.mark_human_required(task, str(e))
            await self.event_bus.emit(Event(
                type=EventType.FIX_CONVERGENCE_FAILED, task_id=task.id, payload={"error": str(e)}
            ))

        self.store.save_graph(self.graph.all_tasks())
        return "done" if self.scheduler.is_done() else "running"

    def _mark_ready_tasks(self) -> None:
        """Move pending tasks to READY when their dependencies have passed."""
        for candidate in self.graph.all_tasks():
            if candidate.status != TaskStatus.PENDING:
                continue
            if not candidate.depends_on:
                transition(candidate, TaskStatus.READY)
                continue
            if all(
                self.graph.get(dep_id).status == TaskStatus.PASSED
                for dep_id in candidate.depends_on
            ):
                transition(candidate, TaskStatus.READY)

    async def run_until_done(self, feature: str) -> str:
        await self.submit(feature)
        for _ in range(30):
            result = await self.run_once()
            if result in ("done", "blocked"):
                return result
        return "timeout"

    async def _execute_task(self, task: Task) -> AgentResult:
        if task.type == "verify":
            verify_result = await self.executor.run_verification()
            output_parts = [verify_result.stdout, verify_result.stderr]
            output = "\n".join(part for part in output_parts if part).strip()
            return AgentResult(
                success=verify_result.success,
                output=output or verify_result.command,
                files_changed=[],
                tokens_used=0,
                model="local",
            )

        # P0: TEST → DEV artifact passthrough
        test_summary = ""
        if task.type == "dev" and task.module in self._test_artifacts:
            test_summary = self._test_artifacts[task.module].to_summary()
        read_code_report = self._read_code_reports.get(task.module, "")
        submitted_requirement = self._submitted_requirements.get(task.module, "")
        upstream_agent_context = self._upstream_agent_context_for_task(task)

        context = self.context_builder.build(
            task_type=task.type, module=task.module,
            failures=[task.failure_reason] if task.failure_reason else None,
            profile=self._profile,
            submitted_requirement=submitted_requirement,
            upstream_agent_context=upstream_agent_context,
            test_summary=test_summary,
            read_code_report=read_code_report,
        )
        prompt = PROMPTS.get(task.type, PROMPTS["dev"])
        agent_result = await self._run_agent(task, prompt, context)

        if agent_result.success and task.type in CODE_PRODUCING_TASKS:
            agent_result = self._apply_agent_patches(task, agent_result)

        # Store output for downstream tasks and artifact extraction
        task.outputs.append(agent_result.output)

        if task.type in CONTEXT_PRODUCING_TASKS and agent_result.success:
            self._record_context_artifact(task, agent_result.output)

        # P0: After TEST passes, extract artifact for DEV
        if task.type == "testgen" and agent_result.success:
            artifact = (
                TestArtifact.from_workspace_files(
                    self.workspace,
                    agent_result.files_changed,
                )
                if agent_result.files_changed
                else TestArtifact.from_agent_output(agent_result.output, task.module)
            )
            if artifact.to_summary():
                self._test_artifacts[task.module] = artifact

        if task.type == "read-code" and agent_result.success:
            self._read_code_reports[task.module] = agent_result.output
            self._write_context_artifact(task.module, "read-code", agent_result.output)

        # P0: After DEV passes, rescan index so subsequent tasks see new code
        if task.type == "dev" and agent_result.success:
            self.repo_index.scan(str(self.workspace))

        return agent_result

    def _apply_agent_patches(self, task: Task, result: AgentResult) -> AgentResult:
        try:
            preview = self.patcher.preview(result.output)
            if not preview:
                return AgentResult(
                    success=False,
                    output="No file patches found in AI output",
                    files_changed=[],
                    tokens_used=result.tokens_used,
                    model=result.model,
                )
            changed_files = [patch.path for patch in preview]
            ok, violations = validate_patch_scope(
                changed_files=changed_files,
                allowed_patterns=_allowed_patterns_for_task(task.type, task.module),
                forbidden_patterns=DEFAULT_FORBIDDEN_PATTERNS,
                workspace=str(self.workspace),
            )
            if not ok:
                return AgentResult(
                    success=False,
                    output=f"Scope violation: {violations}",
                    files_changed=[],
                    tokens_used=result.tokens_used,
                    model=result.model,
                )
            applied = self.patcher.extract_and_apply(result.output)
            return AgentResult(
                success=True,
                output=result.output,
                files_changed=[patch.path for patch in applied],
                tokens_used=result.tokens_used,
                model=result.model,
            )
        except PatchApplyError as exc:
            return AgentResult(
                success=False,
                output=str(exc),
                files_changed=[],
                tokens_used=result.tokens_used,
                model=result.model,
            )

    async def _run_agent(self, task: Task, prompt: str, context: str) -> AgentResult:
        metadata = self._agent_metadata_for_task(task)
        expected_output = _expected_output_for_task(task.type)
        accepts_metadata = False
        accepts_expected_output = False
        try:
            signature = inspect.signature(self.adapter.run)
            parameters = signature.parameters.values()
            accepts_kwargs = any(
                parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in parameters
            )
            allowed = set(signature.parameters)
            accepts_metadata = accepts_kwargs or "metadata" in allowed
            accepts_expected_output = accepts_kwargs or "expected_output" in allowed
        except (TypeError, ValueError):
            pass

        try:
            if accepts_metadata and accepts_expected_output:
                return await self.adapter.run(
                    task.type,
                    prompt,
                    context,
                    str(self.workspace),
                    metadata=metadata,
                    expected_output=expected_output,
                )
            if accepts_metadata:
                return await self.adapter.run(
                    task.type,
                    prompt,
                    context,
                    str(self.workspace),
                    metadata=metadata,
                )
            if accepts_expected_output:
                return await self.adapter.run(
                    task.type,
                    prompt,
                    context,
                    str(self.workspace),
                    expected_output=expected_output,
                )
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise

        return await self.adapter.run(task.type, prompt, context, str(self.workspace))

    def _agent_metadata_for_task(self, task: Task) -> dict[str, object]:
        return {
            "task_id": task.id,
            "module": task.module,
            "allowed_patterns": _allowed_patterns_for_task(task.type, task.module),
            "code_producing": task.type in CODE_PRODUCING_TASKS,
            "attempt": task.retry_count + 1,
            "retry_count": task.retry_count,
        }

    async def _handle_failure(self, task: Task, result: AgentResult) -> None:
        self.scheduler.mark_failed(task, result.output[:500])
        await self.event_bus.emit(Event(
            type=EventType.TASK_FAILED, task_id=task.id, payload={"reason": result.output[:200]}
        ))

        if task.type == "verify":
            try:
                await self.fix_loop.run(task, str(self.workspace))
                self.scheduler.mark_passed(task)
                self._mark_ready_tasks()
                await self.event_bus.emit(Event(type=EventType.TASK_PASSED, task_id=task.id))
            except FixLoopConvergence as e:
                self.scheduler.mark_human_required(task, str(e))
                await self.event_bus.emit(Event(
                    type=EventType.FIX_CONVERGENCE_FAILED, task_id=task.id, payload={"error": str(e)}
                ))
        else:
            self.scheduler.mark_human_required(task, result.output[:500])
            await self.event_bus.emit(Event(type=EventType.TASK_HUMAN_REQUIRED, task_id=task.id))

    def _submitted_requirement_from_inputs(
        self,
        requirement_path: str,
        requirement_text: str,
    ) -> str:
        if requirement_text.strip():
            return requirement_text.strip()
        if not requirement_path:
            return ""

        path = Path(requirement_path)
        if not path.is_absolute():
            path = self.workspace / path
        try:
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def _load_context_artifacts_from_disk(self) -> None:
        root = self.workspace / ".ai-factory" / "artifacts" / "context"
        if not root.exists():
            return
        for module_dir in root.iterdir():
            if not module_dir.is_dir():
                continue
            module = module_dir.name
            for artifact_file in module_dir.glob("*.md"):
                try:
                    content = artifact_file.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                artifact_name = artifact_file.stem
                if artifact_name == "submitted-requirement":
                    self._submitted_requirements[module] = content
                    continue
                self._context_artifacts.setdefault(module, {})[artifact_name] = content

    def _hydrate_context_artifacts_from_task(self, task: Task) -> None:
        if not task.outputs:
            return
        latest_output = task.outputs[-1]
        if task.type in CONTEXT_PRODUCING_TASKS:
            self._context_artifacts.setdefault(task.module, {})[task.type] = latest_output
        if task.type == "read-code":
            self._read_code_reports[task.module] = latest_output

    def _record_context_artifact(self, task: Task, output: str) -> None:
        self._context_artifacts.setdefault(task.module, {})[task.type] = output
        self._write_context_artifact(task.module, task.type, output)

    def _write_context_artifact(
        self,
        module: str,
        artifact_name: str,
        content: str,
    ) -> None:
        artifact_dir = (
            self.workspace
            / ".ai-factory"
            / "artifacts"
            / "context"
            / _safe_artifact_key(module)
        )
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / f"{artifact_name}.md").write_text(content, encoding="utf-8")

    def _upstream_agent_context_for_task(self, task: Task) -> str:
        module_artifacts = self._context_artifacts.get(task.module, {})
        if not module_artifacts:
            return ""

        allowed = {
            "requirement": (),
            "design": ("requirement",),
            "read-code": ("requirement", "design"),
            "testgen": ("requirement", "design", "ui-design"),
            "dev": ("requirement", "design", "ui-design"),
            "verify": ("requirement", "design", "ui-design"),
            "review": ("requirement", "design", "ui-design"),
            "ui-design": ("requirement", "design"),
            "component-test": ("requirement", "design", "ui-design"),
            "page-dev": ("requirement", "design", "ui-design"),
            "e2e-test": ("requirement", "design", "ui-design"),
        }.get(task.type, CONTEXT_ARTIFACT_ORDER)

        sections: list[str] = []
        for artifact_name in allowed:
            output = module_artifacts.get(artifact_name)
            if not output:
                continue
            sections.append(
                f"### {artifact_name}\n\n{_truncate_words(output, max_words=1200)}"
            )

        if not sections:
            return ""
        return "## Upstream Agent Artifacts\n\n" + "\n\n".join(sections)

    def status(self) -> dict:
        tasks = self.graph.all_tasks()
        counts: dict[str, int] = {}
        for t in tasks:
            s = t.status.value
            counts[s] = counts.get(s, 0) + 1
        counts["total"] = len(tasks)

        # Split frontend/backend
        be_tasks = [t for t in tasks if not t.id.startswith("FE-")]
        fe_tasks = [t for t in tasks if t.id.startswith("FE-")]
        be_passed = sum(1 for t in be_tasks if t.status.value == "passed")
        fe_passed = sum(1 for t in fe_tasks if t.status.value == "passed")

        result = {"total": counts["total"], "by_status": counts}
        if self._plan:
            result["plan"] = {
                "type": self._plan.project_type.value,
                "need_frontend": self._plan.need_frontend,
                "need_backend": self._plan.need_backend,
                "reason": self._plan.reason,
            }
        if be_tasks:
            result["backend"] = {"total": len(be_tasks), "passed": be_passed}
        if fe_tasks:
            result["frontend"] = {"total": len(fe_tasks), "passed": fe_passed}
        return result


def _safe_artifact_key(module: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", module.strip()).strip("-")
    return slug or "global"


def _truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]) + "\n\n[...truncated]"


def _expected_output_for_task(task_type: str) -> str:
    return "file-patch" if task_type in CODE_PRODUCING_TASKS else "markdown"


def _allowed_patterns_for_task(task_type: str, module: str = "") -> list[str]:
    module_path = module.replace("-", "_")
    if task_type in ("testgen", "component-test", "e2e-test"):
        return [
            "tests/*",
            "backend/tests/*",
            "frontend/src/*",
        ]
    if task_type == "page-dev":
        return [
            "frontend/src/*",
            "app/*",
        ]
    if task_type == "docs":
        return [
            "README.md",
            "docs/*",
            "*.md",
        ]
    if task_type == "dev":
        return [
            f"backend/app/{module}/*",
            f"backend/app/{module_path}/*",
            f"app/{module}/*",
            f"app/{module_path}/*",
            "src/*",
            "include/*",
            "CMakeLists.txt",
            "cmake/*",
        ]
    return ["*"]
