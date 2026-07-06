import asyncio
import subprocess
import tempfile
from pathlib import Path

from ai_runtime.runtime import AIRuntime, PROMPTS
from ai_runtime.task import TaskStatus
from ai_runtime.task import Task
from ai_runtime.artifact import TestArtifact
from ai_runtime.agent_adapter import AgentAdapter, AgentRequest, AgentResult
from ai_runtime.executor import ExecResult


def _init_git_repo(path: str | Path) -> None:
    """Initialize a git repo at path with user configured."""
    subprocess.run(["git", "init"], cwd=path, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=path, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=path, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "initial"],
        cwd=path, capture_output=True, check=True,
    )


def test_runtime_creates_without_error():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        assert rt.workspace is not None
        assert rt.graph is not None
        assert rt.scheduler is not None


async def test_submit_creates_7_tasks():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        feature = await rt.submit("todo-crud")
        assert feature == "todo-crud"
        assert rt.graph.task_count() == 7


async def test_submit_tasks_form_linear_dag():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        await rt.submit("todo-crud")
        tasks = rt.graph.all_tasks()
        ids = {t.id for t in tasks}
        assert "REQ-TODO_CRUD" in ids
        assert "DESIGN-TODO_CRUD" in ids
        assert "READ-TODO_CRUD" in ids
        assert "TEST-TODO_CRUD" in ids
        assert "DEV-TODO_CRUD" in ids
        assert "VERIFY-TODO_CRUD" in ids
        assert "REVIEW-TODO_CRUD" in ids
        assert rt.graph.get("READ-TODO_CRUD").depends_on == ["DESIGN-TODO_CRUD"]
        assert rt.graph.get("TEST-TODO_CRUD").depends_on == ["READ-TODO_CRUD"]


def test_status_counts_tasks():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        s = rt.status()
        assert s["total"] == 0
        assert s.get("pending", 0) == 0


async def test_run_once_on_empty_graph_returns_done():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        result = await rt.run_once()
        assert result == "done"


def test_scheduler_picks_root_task():
    """Submit a feature and verify scheduler picks the ready root task."""
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        asyncio.run(rt.submit("test-feature"))

        req = rt.graph.get("REQ-TEST_FEATURE")
        assert req.status == TaskStatus.READY

        # Scheduler should now return root task as ready
        t = rt.scheduler.next_ready()
        assert t is not None
        assert t.id == "REQ-TEST_FEATURE"

        # Dispatch through scheduler directly (bypasses agent adapter)
        rt.scheduler.dispatch(t)
        assert t.status == TaskStatus.RUNNING


def test_prompts_have_all_task_types():
    assert "requirement" in PROMPTS
    assert "design" in PROMPTS
    assert "read-code" in PROMPTS
    assert "testgen" in PROMPTS
    assert "dev" in PROMPTS
    assert "review" in PROMPTS
    assert "docs" in PROMPTS


# ── P0: RepositoryIndex initialization ──────────────────────────


def test_runtime_initializes_repo_index():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        assert rt.repo_index is not None
        # Fresh workspace should have empty index
        assert len(rt.repo_index) == 0


def test_runtime_scans_existing_code():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        # Create pre-existing code
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User(BaseModel): pass\n")

        rt = AIRuntime(d)
        assert len(rt.repo_index) > 0
        assert len(rt.repo_index.query("User")) == 1


def test_repo_index_passed_to_context_builder():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        # Context builder should reference the same index
        assert rt.context_builder._repo_index is rt.repo_index


# ── P0: TestArtifact passthrough ────────────────────────────────


def test_test_artifacts_dict_initialized():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        assert rt._test_artifacts == {}


def test_read_code_reports_dict_initialized():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        assert rt._read_code_reports == {}


def test_test_artifact_extracted_from_agent_output():
    """_execute_task stores TestArtifact when testgen task succeeds."""
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Requirement")
        Path(d, "docs", "design.md").write_text("Design")

        rt = AIRuntime(d)
        # Simulate TEST task output containing test functions
        test_output = """
```python:tests/test_user.py
async def test_create_user(client):
    resp = await client.post("/users", json={"name": "A"})
    assert resp.status_code == 201

async def test_get_user(client):
    resp = await client.get("/users/1")
    assert resp.status_code == 200
```
"""
        artifact = TestArtifact.from_agent_output(test_output)
        rt._test_artifacts["user"] = artifact

        assert "user" in rt._test_artifacts
        assert "test_create_user" in rt._test_artifacts["user"].test_functions
        assert "test_get_user" in rt._test_artifacts["user"].test_functions
        assert len(rt._test_artifacts["user"].api_contracts) == 2


def test_dev_task_context_includes_test_summary():
    """Context built for DEV task includes test artifact summary."""
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Requirement")
        Path(d, "docs", "design.md").write_text("Design")

        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User(BaseModel): pass\n")

        # Use fresh runtime so repo_index sees the code
        rt = AIRuntime(d)

        # Simulate test artifact stored for module "user"
        artifact = TestArtifact(
            test_functions=["test_create_user"],
            api_contracts=[{"method": "POST", "path": "/users"}],
        )
        rt._test_artifacts["user"] = artifact

        # Build context as _execute_task would for a DEV task
        test_summary = rt._test_artifacts["user"].to_summary()
        ctx = rt.context_builder.build(
            task_type="dev", module="user", test_summary=test_summary,
        )

        assert "Tests That Will Run" in ctx
        assert "test_create_user" in ctx
        assert "POST /users" in ctx
        assert "Workspace Context" in ctx
        assert "class User" in ctx


async def test_read_code_report_is_injected_into_downstream_context():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        rt._read_code_reports["platform-io"] = "## Read-Code Report\n- Missing test_can_adapter.cpp"

        seen_contexts: list[str] = []

        async def record_context(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            seen_contexts.append(context)
            return AgentResult(success=True, output="OK", files_changed=[], tokens_used=0, model="test")

        rt.adapter.run = record_context  # type: ignore[method-assign]
        await rt._execute_task(Task(id="TEST-PLATFORM_IO", type="testgen", module="platform-io"))

        assert "Read-Code Report" in seen_contexts[0]
        assert "Missing test_can_adapter.cpp" in seen_contexts[0]


async def test_submitted_requirement_text_is_injected_into_requirement_context():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        await rt.submit(
            "user",
            requirement_text="Create user management with audit log.",
        )

        seen_contexts: list[str] = []

        async def record_context(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            seen_contexts.append(context)
            return AgentResult(
                success=True,
                output="## Structured Requirements\n- Users need audit logs",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = record_context  # type: ignore[method-assign]
        await rt._execute_task(rt.graph.get("REQ-USER"))

        assert "Submitted Requirement" in seen_contexts[0]
        assert "Create user management with audit log." in seen_contexts[0]


async def test_requirement_output_is_injected_into_design_context_and_persisted():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def requirement_agent(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(
                success=True,
                output="## Structured Requirements\n- Generated by REQ agent",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = requirement_agent  # type: ignore[method-assign]
        req_result = await rt._execute_task(Task(id="REQ-USER", type="requirement", module="user"))
        assert req_result.success is True

        artifact_file = Path(d, ".ai-factory", "artifacts", "context", "user", "requirement.md")
        assert artifact_file.exists()
        assert "Generated by REQ agent" in artifact_file.read_text()

        seen_contexts: list[str] = []

        async def design_agent(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            seen_contexts.append(context)
            return AgentResult(
                success=True,
                output="## Architecture\n- Uses the generated requirement",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = design_agent  # type: ignore[method-assign]
        design_result = await rt._execute_task(Task(id="DESIGN-USER", type="design", module="user"))

        assert design_result.success is True
        assert "Upstream Agent Artifacts" in seen_contexts[0]
        assert "Generated by REQ agent" in seen_contexts[0]


async def test_testgen_writes_tests_and_dev_context_uses_disk_test_contents():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def tests_agent(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(
                success=True,
                output=(
                    "```python:tests/test_user_api.py\n"
                    "async def test_create_user(client):\n"
                    "    response = await client.post('/users', json={'name': 'A'})\n"
                    "    assert response.status_code == 201\n"
                    "```\n"
                ),
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = tests_agent  # type: ignore[method-assign]
        test_result = await rt._execute_task(Task(id="TEST-USER", type="testgen", module="user"))

        test_file = Path(d, "tests", "test_user_api.py")
        assert test_result.success is True
        assert test_file.exists()
        assert "assert response.status_code == 201" in test_file.read_text()

        seen_contexts: list[str] = []

        async def dev_agent(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            seen_contexts.append(context)
            return AgentResult(
                success=True,
                output="```python:backend/app/user/service.py\ndef create_user():\n    return {'id': 1}\n```",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = dev_agent  # type: ignore[method-assign]
        dev_result = await rt._execute_task(Task(id="DEV-USER", type="dev", module="user"))

        assert dev_result.success is True
        assert "tests/test_user_api.py" in seen_contexts[0]
        assert "assert response.status_code == 201" in seen_contexts[0]


async def test_read_code_task_output_is_stored_for_downstream_tasks():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def report(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(success=True, output="## Read-Code Report\n- Symbols scanned", files_changed=[], tokens_used=0, model="test")

        rt.adapter.run = report  # type: ignore[method-assign]
        result = await rt._execute_task(Task(id="READ-PLATFORM_IO", type="read-code", module="platform-io"))

        assert result.success is True
        assert rt._read_code_reports["platform-io"] == "## Read-Code Report\n- Symbols scanned"


async def test_verify_task_runs_local_verification_not_agent():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def fail_if_called(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            raise AssertionError("verify should not call the agent adapter")

        async def pass_verification() -> ExecResult:
            return ExecResult(success=True, command="verify", stdout="ok", stderr="", exit_code=0)

        rt.adapter.run = fail_if_called  # type: ignore[method-assign]
        rt.executor.run_verification = pass_verification  # type: ignore[method-assign]

        result = await rt._execute_task(Task(id="VERIFY-PLATFORM_IO", type="verify", module="platform-io"))

        assert result.success is True
        assert result.output == "ok"


async def test_dev_task_applies_agent_code_blocks_and_rescans_index():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def codegen(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(
                success=True,
                output="```python:backend/app/user/service.py\ndef get_user():\n    return {'id': 1}\n```",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = codegen  # type: ignore[method-assign]
        result = await rt._execute_task(Task(id="DEV-USER", type="dev", module="user"))

        generated = Path(d, "backend", "app", "user", "service.py")
        assert result.success is True
        assert result.files_changed == ["backend/app/user/service.py"]
        assert "def get_user" in generated.read_text()
        assert rt.repo_index.query("get_user")


async def test_runtime_accepts_host_agent_adapter_for_codegen():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)

        async def host_handler(request: AgentRequest) -> AgentResult:
            assert request.task_type == "dev"
            return AgentResult(
                success=True,
                output="```python:backend/app/user/service.py\ndef get_user():\n    return {'id': 1}\n```",
                files_changed=[],
                tokens_used=0,
                model="host",
            )

        rt = AIRuntime(d, agent_adapter=AgentAdapter.host_mode(host_handler=host_handler))

        result = await rt._execute_task(Task(id="DEV-USER", type="dev", module="user"))

        generated = Path(d, "backend", "app", "user", "service.py")
        assert result.success is True
        assert result.model == "host"
        assert result.files_changed == ["backend/app/user/service.py"]
        assert "def get_user" in generated.read_text()


async def test_runtime_passes_task_metadata_to_host_agent():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        seen: list[AgentRequest] = []

        async def host_handler(request: AgentRequest) -> AgentResult:
            seen.append(request)
            return AgentResult(
                success=True,
                output="```python:backend/app/user/service.py\ndef get_user():\n    return {'id': 1}\n```",
                files_changed=[],
                tokens_used=0,
                model="host",
            )

        rt = AIRuntime(d, agent_adapter=AgentAdapter.host_mode(host_handler=host_handler))

        result = await rt._execute_task(
            Task(id="DEV-USER", type="dev", module="user", retry_count=2)
        )

        assert result.success is True
        metadata = seen[0].metadata
        assert metadata["task_id"] == "DEV-USER"
        assert metadata["module"] == "user"
        assert metadata["code_producing"] is True
        assert metadata["retry_count"] == 2
        assert "backend/app/user/*" in metadata["allowed_patterns"]
        assert seen[0].expected_output == "file-patch"


async def test_code_generation_task_fails_when_no_patch_blocks_are_returned():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def no_patch(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(success=True, output="I implemented it conceptually.", files_changed=[], tokens_used=0, model="test")

        rt.adapter.run = no_patch  # type: ignore[method-assign]
        result = await rt._execute_task(Task(id="DEV-USER", type="dev", module="user"))

        assert result.success is False
        assert "No file patches" in result.output


async def test_generated_patch_outside_task_scope_fails_before_write():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)

        async def out_of_scope(task_type: str, prompt: str, context: str, workspace: str) -> AgentResult:
            return AgentResult(
                success=True,
                output="```python:.ai-factory/state/secret.py\nx = 1\n```",
                files_changed=[],
                tokens_used=0,
                model="test",
            )

        rt.adapter.run = out_of_scope  # type: ignore[method-assign]
        result = await rt._execute_task(Task(id="DEV-USER", type="dev", module="user"))

        assert result.success is False
        assert "Scope violation" in result.output
        assert not Path(d, ".ai-factory", "state", "secret.py").exists()
