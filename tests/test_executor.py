import tempfile
import sys
from pathlib import Path

from ai_runtime.executor import ExecutionRunner, ExecResult

PROJECT_ROOT = Path(__file__).parent.parent


async def test_exec_result_defaults():
    r = ExecResult(success=True, command="pytest", stdout="OK", stderr="", exit_code=0)
    assert r.success is True
    assert r.command == "pytest"
    assert r.exit_code == 0


def test_runner_accepts_workspace():
    runner = ExecutionRunner("/tmp")
    assert runner.workspace == "/tmp"


async def test_run_verification_fails_cpp_missing_cmake_reference_before_build():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "CMakeLists.txt").write_text("""
cmake_minimum_required(VERSION 3.20)
project(platform_io)
add_executable(platform_io_tests tests/test_missing.cpp)
""")

        runner = ExecutionRunner(d)
        result = await runner.run_verification()

        assert result.success is False
        assert result.command == "static-cpp-checks"
        assert "CMake references missing file: tests/test_missing.cpp" in result.stdout


async def test_run_verification_fails_cpp_placeholder_tests_before_build():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "CMakeLists.txt").write_text("""
cmake_minimum_required(VERSION 3.20)
project(platform_io)
add_executable(platform_io_tests tests/test_tcp_adapter.cpp)
""")
        Path(d, "tests").mkdir()
        Path(d, "tests", "test_tcp_adapter.cpp").write_text("""
#include <gtest/gtest.h>
TEST(TcpAdapterTest, Placeholder) {
  EXPECT_TRUE(true);
}
""")

        runner = ExecutionRunner(d)
        result = await runner.run_verification()

        assert result.success is False
        assert result.command == "static-cpp-checks"
        assert "Placeholder test body: tests/test_tcp_adapter.cpp" in result.stdout


async def test_run_cpp_verification_uses_clean_build_dir_and_testing_enabled():
    commands: list[list[str]] = []

    class RecordingRunner(ExecutionRunner):
        async def _run(self, *args: str, timeout: int = 120) -> ExecResult:
            commands.append(list(args))
            return ExecResult(success=True, command=" ".join(args), stdout="", stderr="", exit_code=0)

    with tempfile.TemporaryDirectory() as d:
        Path(d, "CMakeLists.txt").write_text("""
cmake_minimum_required(VERSION 3.20)
project(platform_io)
add_library(platform_io src/lib.cpp)
add_executable(platform_io_tests tests/test_lib.cpp)
enable_testing()
add_test(NAME platform_io_tests COMMAND platform_io_tests)
""")
        Path(d, "src").mkdir()
        Path(d, "src", "lib.cpp").write_text("int answer() { return 42; }\n")
        Path(d, "tests").mkdir()
        Path(d, "tests", "test_lib.cpp").write_text("""
#include <gtest/gtest.h>
int answer();
TEST(LibTest, ReturnsAnswer) {
  EXPECT_EQ(answer(), 42);
}
""")

        runner = RecordingRunner(d)
        result = await runner.run_verification()

        assert result.success is True
        configure = commands[0]
        build = commands[1]
        test = commands[2]
        assert configure[:2] == ["cmake", "-S"]
        assert configure[2] == "."
        assert configure[3] == "-B"
        assert configure[4].startswith("/tmp/")
        assert "-DBUILD_TESTING=ON" in configure
        assert build[:2] == ["cmake", "--build"]
        assert build[2] == configure[4]
        assert test[:2] == ["ctest", "--test-dir"]
        assert test[2] == configure[4]


async def test_run_pytest_uses_current_python_interpreter():
    commands: list[list[str]] = []

    class RecordingRunner(ExecutionRunner):
        async def _run(self, *args: str, timeout: int = 120) -> ExecResult:
            commands.append(list(args))
            return ExecResult(success=True, command=" ".join(args), stdout="", stderr="", exit_code=0)

    runner = RecordingRunner("/tmp")

    result = await runner.run_pytest()

    assert result.success is True
    assert commands[0][:3] == [sys.executable, "-m", "pytest"]


async def test_run_returns_exec_result_when_tool_is_missing():
    runner = ExecutionRunner("/tmp")

    result = await runner._run("agentdevos-tool-that-does-not-exist")

    assert result.success is False
    assert result.command == "agentdevos-tool-that-does-not-exist"
    assert result.exit_code == 127
    assert "tool not found" in result.stderr


async def test_run_pytest_executes():
    """Real subprocess test — runs pytest on the ai-runtime project itself.

    `run_pytest` ignores `test_executor.py` to prevent recursive subprocess
    spawning during testing. ruff/mypy scan full project — this is intentional.
    """
    runner = ExecutionRunner(str(PROJECT_ROOT))
    result = await runner.run_pytest()
    assert result.success is True, f"pytest should pass, got: {result.stderr}"


async def test_run_ruff_executes():
    """Real subprocess test — runs ruff check on the project."""
    runner = ExecutionRunner(str(PROJECT_ROOT))
    result = await runner.run_ruff()
    assert result.success is True, f"ruff should pass, got: {result.stderr}"


async def test_run_mypy_executes():
    """Real subprocess test — runs mypy on the project."""
    runner = ExecutionRunner(str(PROJECT_ROOT))
    result = await runner.run_mypy()
    assert result.success is True, f"mypy should pass, got: {result.stderr}"
