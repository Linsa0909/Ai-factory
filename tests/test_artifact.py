"""Tests for TestArtifact — TEST → DEV artifact passthrough."""

import tempfile
from pathlib import Path

from ai_runtime.artifact import TestArtifact


# ── to_summary() ────────────────────────────────────────────────


def test_to_summary_with_data():
    artifact = TestArtifact(
        test_files=["tests/test_user.py"],
        test_functions=["test_create_user", "test_get_user", "test_delete_user"],
        test_contents={
            "tests/test_user.py": "async def test_create_user(client):\n    assert response.status_code == 201\n",
        },
        api_contracts=[
            {"method": "POST", "path": "/users"},
            {"method": "GET", "path": "/users"},
            {"method": "DELETE", "path": "/users/{id}"},
        ],
    )
    summary = artifact.to_summary()

    assert "Tests That Will Run" in summary
    assert "tests/test_user.py" in summary
    assert "test_create_user" in summary
    assert "test_get_user" in summary
    assert "test_delete_user" in summary
    assert "Expected API Contracts" in summary
    assert "POST /users" in summary
    assert "GET /users" in summary
    assert "DELETE /users/{id}" in summary
    assert "response.status_code == 201" in summary


def test_to_summary_empty():
    artifact = TestArtifact()
    assert artifact.to_summary() == ""


def test_to_summary_only_functions():
    artifact = TestArtifact(test_functions=["test_foo", "test_bar"])
    summary = artifact.to_summary()
    assert "test_foo" in summary
    assert "test_bar" in summary
    assert "API Contracts" not in summary


def test_to_summary_only_contracts():
    artifact = TestArtifact(
        api_contracts=[{"method": "GET", "path": "/health"}]
    )
    summary = artifact.to_summary()
    assert "GET /health" in summary
    assert "Test Functions" not in summary


# ── from_agent_output() ─────────────────────────────────────────


def test_from_agent_output_extracts_test_functions():
    output = """
```python:tests/test_user.py
import pytest
from httpx import AsyncClient

async def test_create_user(client: AsyncClient):
    response = await client.post("/users", json={"name": "Alice"})
    assert response.status_code == 201

async def test_get_user(client: AsyncClient):
    response = await client.get("/users/1")
    assert response.status_code == 200

def test_delete_user(client: AsyncClient):
    response = await client.delete("/users/1")
    assert response.status_code == 204
```
"""
    artifact = TestArtifact.from_agent_output(output)
    assert "test_create_user" in artifact.test_functions
    assert "test_get_user" in artifact.test_functions
    assert "test_delete_user" in artifact.test_functions


def test_from_agent_output_extracts_api_contracts():
    output = """
async def test_create_user(client):
    response = await client.post("/users", json={"name": "Alice"})

async def test_get_user(client):
    response = await client.get("/users/1")

async def test_update_user(client):
    response = await client.put("/users/1", json={"name": "Bob"})

async def test_delete_user(client):
    response = await client.delete("/users/1")
"""
    artifact = TestArtifact.from_agent_output(output)
    methods = {c["method"] for c in artifact.api_contracts}
    paths = {c["path"] for c in artifact.api_contracts}
    assert methods == {"POST", "GET", "PUT", "DELETE"}
    assert "/users" in paths
    assert "/users/1" in paths


def test_from_agent_output_deduplicates_contracts():
    output = """
async def test_a(client):
    response = await client.get("/users")

async def test_b(client):
    response = await client.get("/users")
"""
    artifact = TestArtifact.from_agent_output(output)
    # Should only have one GET /users entry
    assert len(artifact.api_contracts) == 1


def test_from_agent_output_empty():
    artifact = TestArtifact.from_agent_output("just some text, no test functions")
    assert artifact.test_functions == []
    assert artifact.api_contracts == []


# ── from_test_files() ───────────────────────────────────────────


def test_from_test_files():
    with tempfile.TemporaryDirectory() as d:
        test_dir = Path(d, "tests")
        test_dir.mkdir()
        (test_dir / "test_api.py").write_text("""
async def test_create_user(client):
    resp = await client.post("/users", json={"name": "A"})
    assert resp.status_code == 201

async def test_list_users(client):
    resp = await client.get("/users")
    assert resp.status_code == 200
""")
        artifact = TestArtifact.from_test_files(test_dir)
        assert "test_create_user" in artifact.test_functions
        assert "test_list_users" in artifact.test_functions
        assert len(artifact.test_files) >= 1
        assert "tests/test_api.py" in artifact.test_contents
        assert "assert resp.status_code == 201" in artifact.test_contents["tests/test_api.py"]


def test_from_workspace_files_extracts_cpp_gtest():
    with tempfile.TemporaryDirectory() as d:
        test_file = Path(d, "tests", "test_widget.cpp")
        test_file.parent.mkdir()
        test_file.write_text("""
#include <gtest/gtest.h>

TEST(WidgetTest, CreatesWidget) {
    EXPECT_EQ(create_widget().id, 1);
}
""")

        artifact = TestArtifact.from_workspace_files(d, ["tests/test_widget.cpp"])

        assert artifact.test_files == ["tests/test_widget.cpp"]
        assert "WidgetTest.CreatesWidget" in artifact.test_functions
        assert "EXPECT_EQ(create_widget().id, 1)" in artifact.test_contents["tests/test_widget.cpp"]


def test_from_test_files_empty_dir():
    with tempfile.TemporaryDirectory() as d:
        test_dir = Path(d, "tests")
        test_dir.mkdir()
        artifact = TestArtifact.from_test_files(test_dir)
        assert artifact.test_functions == []
