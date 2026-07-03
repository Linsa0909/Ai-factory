"""Tests for RepositoryIndex — symbol scanning and querying."""

import tempfile
from pathlib import Path

from ai_runtime.repository_index import (
    RepositoryIndex,
    SymbolInfo,
    _infer_module,
    _kind_prefix,
)


# ── SymbolInfo ──────────────────────────────────────────────────


def test_symbol_info_summary_line():
    sym = SymbolInfo(
        name="User", kind="class", file="backend/app/user/models.py",
        line=5, signature="class User(BaseModel)", module="user",
    )
    line = sym.to_summary_line()
    assert "class User(BaseModel)" in line
    assert "models.py:5" in line


# ── Module inference ────────────────────────────────────────────


def test_infer_module_from_app_path():
    assert _infer_module("backend/app/user/models.py") == "user"
    assert _infer_module("backend/app/auth/jwt.py") == "auth"


def test_infer_module_no_app_in_path():
    assert _infer_module("backend/models.py") == ""
    assert _infer_module("src/main.py") == ""


# ── Kind prefix ─────────────────────────────────────────────────


def test_kind_prefix_known_kinds():
    assert _kind_prefix("class") == "C"
    assert _kind_prefix("function") == "F"
    assert _kind_prefix("async_func") == "AF"
    assert _kind_prefix("route") == "R"


def test_kind_prefix_unknown():
    assert _kind_prefix("nonexistent") == "?"


# ── Empty workspace ─────────────────────────────────────────────


def test_scan_empty_workspace():
    with tempfile.TemporaryDirectory() as d:
        index = RepositoryIndex()
        index.scan(d)
        assert len(index) == 0
        assert index.all_symbols() == []


def test_scan_no_backend_dir():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "frontend").mkdir()
        index = RepositoryIndex()
        index.scan(d)
        assert len(index) == 0


def test_scan_cpp_headers_sources_and_cmake_refs():
    with tempfile.TemporaryDirectory() as d:
        include = Path(d, "include", "platform_io")
        include.mkdir(parents=True)
        (include / "io_utils.h").write_text("""
#pragma once
#include <cstddef>
namespace platform_io {
class TcpAdapter;
enum class IoMode { Blocking, NonBlocking };
bool send_all(int fd, const void* data, size_t size);
}
""")

        src = Path(d, "src")
        src.mkdir()
        (src / "tcp_adapter.cpp").write_text("""
#include "platform_io/io_utils.h"
namespace platform_io {
bool send_all(int fd, const void* data, size_t size) { return true; }
}
""")

        tests = Path(d, "tests")
        tests.mkdir()
        (tests / "test_tcp_adapter.cpp").write_text("""
#include <gtest/gtest.h>
TEST(TcpAdapterTest, SendsBytes) {
  EXPECT_TRUE(true);
}
""")

        Path(d, "CMakeLists.txt").write_text("""
add_library(platform_io src/tcp_adapter.cpp)
add_executable(platform_io_tests tests/test_tcp_adapter.cpp tests/test_missing.cpp)
""")

        index = RepositoryIndex()
        index.scan(d)

        assert index.query("TcpAdapter")[0].kind == "class"
        assert index.query("IoMode")[0].kind == "enum"
        assert any(sym.file == "src/tcp_adapter.cpp" for sym in index.query("send_all"))
        assert any(sym.kind == "include" and sym.name == "platform_io/io_utils.h" for sym in index.all_symbols())
        assert index.missing_file_references(d) == ["tests/test_missing.cpp"]


def test_cmake_scan_ignores_generated_build_directories():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "CMakeLists.txt").write_text("add_library(platform_io src/lib.cpp)\n")
        Path(d, "src").mkdir()
        Path(d, "src", "lib.cpp").write_text("")
        generated = Path(d, "build", "CMakeFiles", "platform_io.dir")
        generated.mkdir(parents=True)
        (generated / "DependInfo.cmake").write_text("set(CMAKE_DEPENDS_DEPENDENCY_FILES src/generated.cpp)\n")

        index = RepositoryIndex()
        index.scan(d)

        assert index.missing_file_references(d) == []


def test_project_tree_includes_cpp_roots():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "include", "platform_io").mkdir(parents=True)
        Path(d, "include", "platform_io", "tcp_adapter.h").write_text("class TcpAdapter;")
        Path(d, "src").mkdir()
        Path(d, "src", "tcp_adapter.cpp").write_text("")
        Path(d, "tests").mkdir()
        Path(d, "tests", "test_tcp_adapter.cpp").write_text("")
        Path(d, "CMakeLists.txt").write_text("")

        index = RepositoryIndex()
        index.scan(d)

        tree = index.project_tree(d)
        assert "CMakeLists.txt" in tree
        assert "include/" in tree
        assert "src/" in tree
        assert "tests/" in tree
        assert "tcp_adapter.cpp" in tree


# ── Python class extraction ─────────────────────────────────────


def test_extract_class_with_bases():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("""
from pydantic import BaseModel
from datetime import datetime

class User(BaseModel):
    id: int
    name: str

class UserCreate(BaseModel):
    name: str
    email: str
""")
        index = RepositoryIndex()
        index.scan(d)

        assert len(index) >= 2

        user_syms = index.query("User")
        assert len(user_syms) == 1
        assert user_syms[0].kind == "class"
        assert "BaseModel" in user_syms[0].signature
        assert user_syms[0].module == "user"

        create_syms = index.query("UserCreate")
        assert len(create_syms) == 1
        assert create_syms[0].kind == "class"


# ── Python function extraction ──────────────────────────────────


def test_extract_functions():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "service.py").write_text("""
from typing import Optional

def get_user(user_id: int) -> dict:
    return {"id": user_id}

async def create_user(data: dict) -> dict:
    return data

def _private_helper():
    pass
""")
        index = RepositoryIndex()
        index.scan(d)

        get_sym = index.query("get_user")
        assert len(get_sym) == 1
        assert get_sym[0].kind == "function"
        assert "user_id: int" in get_sym[0].signature

        create_sym = index.query("create_user")
        assert len(create_sym) == 1
        assert create_sym[0].kind == "async_func"
        assert "async def" in create_sym[0].signature

        # Private functions are skipped
        assert index.query("_private_helper") == []


# ── Route extraction ────────────────────────────────────────────


def test_extract_fastapi_routes():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "router.py").write_text("""
from fastapi import APIRouter

router = APIRouter()

@router.get("/users")
def list_users():
    pass

@router.post("/users")
def create_user():
    pass

@router.get("/users/{user_id}")
def get_user(user_id: int):
    pass

@router.delete("/users/{user_id}")
def delete_user(user_id: int):
    pass
""")
        index = RepositoryIndex()
        index.scan(d)

        routes = [s for s in index.all_symbols() if s.kind == "route"]
        assert len(routes) == 4

        route_paths = {s.signature for s in routes}
        assert "GET /users" in route_paths
        assert "POST /users" in route_paths
        assert "GET /users/{user_id}" in route_paths
        assert "DELETE /users/{user_id}" in route_paths


# ── Query by module ─────────────────────────────────────────────


def test_query_module():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User: pass\n")
        (backend / "service.py").write_text("def get_user(): pass\n")

        auth = Path(d, "backend", "app", "auth")
        auth.mkdir(parents=True)
        (auth / "jwt.py").write_text("def create_token(): pass\n")

        index = RepositoryIndex()
        index.scan(d)

        user_syms = index.query_module("user")
        user_names = {s.name for s in user_syms}
        assert "User" in user_names
        assert "get_user" in user_names

        auth_syms = index.query_module("auth")
        auth_names = {s.name for s in auth_syms}
        assert "create_token" in auth_names


# ── Summary generation ──────────────────────────────────────────


def test_summary_for_module():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User(BaseModel): pass\n")
        (backend / "service.py").write_text("async def create_user(data): pass\n")

        index = RepositoryIndex()
        index.scan(d)

        summary = index.summary_for_module("user")
        assert "Symbols in user/" in summary
        assert "class User" in summary
        assert "create_user" in summary


def test_summary_for_nonexistent_module():
    index = RepositoryIndex()
    assert index.summary_for_module("nonexistent") == ""


# ── Project tree ────────────────────────────────────────────────


def test_project_tree():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User: pass\n")
        (backend / "service.py").write_text("def get_user(): pass\n")

        index = RepositoryIndex()
        index.scan(d)

        tree = index.project_tree(d)
        assert "Project Structure" in tree
        assert "user/" in tree
        assert "models.py" in tree
        assert "service.py" in tree


def test_project_tree_empty():
    with tempfile.TemporaryDirectory() as d:
        index = RepositoryIndex()
        index.scan(d)
        assert index.project_tree(d) == ""


# ── Nearby modules ──────────────────────────────────────────────


def test_nearby_modules():
    with tempfile.TemporaryDirectory() as d:
        for mod in ("user", "auth", "order"):
            p = Path(d, "backend", "app", mod)
            p.mkdir(parents=True)
            (p / "models.py").write_text(f"class {mod.title()}Model: pass\n")

        index = RepositoryIndex()
        index.scan(d)

        nearby = index.summary_nearby("user")
        assert "Nearby Modules" in nearby
        assert "auth/" in nearby or "order/" in nearby


# ── Syntax error handling ───────────────────────────────────────


def test_skip_syntax_error_files():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "broken.py").write_text("class Bad: {{{{{\n")
        (backend / "good.py").write_text("class Good: pass\n")

        index = RepositoryIndex()
        index.scan(d)

        assert len(index.query("Good")) == 1
        assert index.query("Bad") == []


# ── Skip __pycache__ and hidden dirs ────────────────────────────


def test_skip_pycache_and_hidden():
    with tempfile.TemporaryDirectory() as d:
        hidden = Path(d, "backend", "app", ".hidden")
        hidden.mkdir(parents=True)
        (hidden / "secret.py").write_text("class Secret: pass\n")

        cache = Path(d, "backend", "__pycache__")
        cache.mkdir(parents=True)
        (cache / "cached.py").write_text("class Cached: pass\n")

        index = RepositoryIndex()
        index.scan(d)

        assert index.query("Secret") == []
        assert index.query("Cached") == []


# ── Rescan clears old data ──────────────────────────────────────


def test_rescan_clears_old_data():
    with tempfile.TemporaryDirectory() as d:
        backend = Path(d, "backend", "app", "user")
        backend.mkdir(parents=True)
        (backend / "models.py").write_text("class User: pass\n")

        index = RepositoryIndex()
        index.scan(d)
        assert len(index) == 1

        # Remove file and rescan
        (backend / "models.py").unlink()
        index.scan(d)
        assert len(index) == 0
