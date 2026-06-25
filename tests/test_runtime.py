import asyncio
import subprocess
import tempfile
from pathlib import Path

from ai_runtime.runtime import AIRuntime, PROMPTS
from ai_runtime.task import TaskStatus
from ai_runtime.fsm import transition
from ai_runtime.artifact import TestArtifact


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


async def test_submit_creates_6_tasks():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        feature = await rt.submit("todo-crud")
        assert feature == "todo-crud"
        assert rt.graph.task_count() == 6


async def test_submit_tasks_form_linear_dag():
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        await rt.submit("todo-crud")
        tasks = rt.graph.all_tasks()
        ids = {t.id for t in tasks}
        assert "REQ-TODO_CRUD" in ids
        assert "DESIGN-TODO_CRUD" in ids
        assert "TEST-TODO_CRUD" in ids
        assert "DEV-TODO_CRUD" in ids
        assert "VERIFY-TODO_CRUD" in ids
        assert "REVIEW-TODO_CRUD" in ids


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
    """Submit a feature and verify scheduler picks the root task after READY transition."""
    with tempfile.TemporaryDirectory() as d:
        _init_git_repo(d)
        rt = AIRuntime(d)
        asyncio.run(rt.submit("test-feature"))

        req = rt.graph.get("REQ-TEST_FEATURE")
        assert req.status == TaskStatus.PENDING

        # Transition to READY (matching runtime's FSM flow)
        transition(req, TaskStatus.READY)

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
