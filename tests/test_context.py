"""Tests for the context builder module."""

import tempfile
from pathlib import Path

from ai_runtime.context import ContextBuilder
from ai_runtime.repository_index import RepositoryIndex


def test_build_reads_requirement_and_design():
    """Context includes content from both requirement.md and design.md."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Requirement content.")
        Path(d, "docs", "design.md").write_text("Design content.")
        builder = ContextBuilder(d)
        ctx = builder.build("codegen")
        assert "Requirement" in ctx
        assert "Design" in ctx


def test_build_reads_root_requirement_and_design_directory():
    """Generated projects may keep docs at requirement.md and design/design.md."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "requirement.md").write_text("Root requirement content.")
        Path(d, "design").mkdir()
        Path(d, "design", "design.md").write_text("Nested design content.")

        builder = ContextBuilder(d)
        ctx = builder.build("codegen")

        assert "Root requirement content." in ctx
        assert "Nested design content." in ctx


def test_build_includes_read_code_report():
    with tempfile.TemporaryDirectory() as d:
        builder = ContextBuilder(d)
        ctx = builder.build("dev", module="platform_io", read_code_report="## Read-Code Report\n- CMakeLists references missing file")

        assert "Read-Code Report" in ctx
        assert "CMakeLists references missing file" in ctx


def test_truncation_at_800_words():
    """Documents longer than 800 words are truncated with a marker."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("word " * 900)
        builder = ContextBuilder(d)
        ctx = builder.build("codegen")
        assert "[...truncated]" in ctx


def test_empty_workspace_returns_empty_string():
    """Build returns empty string when there are no docs and no failures."""
    with tempfile.TemporaryDirectory() as d:
        builder = ContextBuilder(d)
        ctx = builder.build("codegen")
        assert ctx == ""


def test_failures_appended():
    """Recent failures appear in the context, limited to the last 3."""
    with tempfile.TemporaryDirectory() as d:
        builder = ContextBuilder(d)
        failures = ["fail 1", "fail 2", "fail 3", "fail 4"]
        ctx = builder.build("codegen", failures=failures)
        # Only last 3 failures should be included
        assert "fail 2" in ctx
        assert "fail 3" in ctx
        assert "fail 4" in ctx
        assert "fail 1" not in ctx


def test_missing_docs_handled_gracefully():
    """Empty docs directory does not cause errors."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        builder = ContextBuilder(d)
        ctx = builder.build("codegen")
        assert ctx == ""


def test_read_error_handled_gracefully():
    """Files that cause UnicodeDecodeError are skipped without crashing."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        doc_path = Path(d, "docs", "requirement.md")
        # Write invalid UTF-8 bytes to trigger UnicodeDecodeError
        doc_path.write_bytes(b"\xff")
        builder = ContextBuilder(d)
        ctx = builder.build("codegen")
        assert ctx == ""


# ── P0: Test Artifact (Layer 3) ─────────────────────────────────


def test_test_summary_injected():
    """Test summary text appears in context when provided."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Req content.")
        builder = ContextBuilder(d)
        ctx = builder.build("dev", module="user", test_summary="## Tests\n- test_foo")
        assert "Tests" in ctx
        assert "test_foo" in ctx


def test_test_summary_omitted_when_empty():
    """Empty test_summary adds nothing to context."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Req content.")
        builder = ContextBuilder(d)
        ctx = builder.build("dev", module="user", test_summary="")
        assert "Tests That Will Run" not in ctx


# ── P0: Workspace Context (Layer 4) ─────────────────────────────


def test_workspace_context_from_repo_index():
    """When repo_index is provided, workspace context appears in output."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Req content.")

        # Create backend code so repo_index has symbols
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User(BaseModel): pass\n")

        repo_index = RepositoryIndex()
        repo_index.scan(d)

        builder = ContextBuilder(d, repo_index=repo_index)
        ctx = builder.build("dev", module="user")

        assert "Workspace Context" in ctx
        assert "Project Structure" in ctx
        assert "Symbols in user/" in ctx
        assert "class User" in ctx


def test_no_workspace_context_without_repo_index():
    """Without repo_index, no workspace context is injected (backward compat)."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Req content.")
        builder = ContextBuilder(d)
        ctx = builder.build("dev", module="user")
        assert "Workspace Context" not in ctx


def test_no_workspace_context_without_module():
    """Even with repo_index, no module means no workspace context."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Req content.")

        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User: pass\n")

        repo_index = RepositoryIndex()
        repo_index.scan(d)

        builder = ContextBuilder(d, repo_index=repo_index)
        ctx = builder.build("dev")
        assert "Workspace Context" not in ctx


# ── P0: Combined layers ─────────────────────────────────────────


def test_all_four_layers():
    """DEV task gets Requirement + Design + Test Artifact + Workspace Context."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "docs").mkdir()
        Path(d, "docs", "requirement.md").write_text("Requirement text.")
        Path(d, "docs", "design.md").write_text("Design text.")

        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User: pass\n")

        repo_index = RepositoryIndex()
        repo_index.scan(d)

        builder = ContextBuilder(d, repo_index=repo_index)
        ctx = builder.build(
            "dev", module="user",
            test_summary="## Tests That Will Run\n\n- test_create",
        )

        assert "Requirement" in ctx
        assert "Design" in ctx
        assert "Tests That Will Run" in ctx
        assert "Workspace Context" in ctx
        assert "class User" in ctx
