"""Execution runner for dev tools and project verification."""

import asyncio
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ai_runtime.repository_index import RepositoryIndex


@dataclass
class ExecResult:
    success: bool
    command: str
    stdout: str
    stderr: str
    exit_code: int


class ExecutionRunner:
    """Run pytest, ruff, mypy in subprocesses with timeouts."""

    def __init__(self, workspace: str) -> None:
        self.workspace = workspace

    async def _run(self, *args: str, timeout: int = 120) -> ExecResult:
        cmd = list(args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=self.workspace,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return ExecResult(
                success=False,
                command=" ".join(cmd),
                stdout="",
                stderr=f"tool not found: {cmd[0]}",
                exit_code=127,
            )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return ExecResult(
                success=False, command=" ".join(cmd),
                stdout="", stderr=f"Timeout after {timeout}s", exit_code=-1,
            )
        return ExecResult(
            success=proc.returncode == 0, command=" ".join(cmd),
            stdout=stdout.decode(errors="replace") if stdout else "",
            stderr=stderr.decode(errors="replace") if stderr else "",
            exit_code=proc.returncode or 0,
        )

    async def run_pytest(self) -> ExecResult:
        return await self._run(
            sys.executable, "-m", "pytest", "tests/",
            "--ignore=tests/test_executor.py",
            "-v", "--tb=short",
        )

    async def run_ruff(self) -> ExecResult:
        return await self._run(sys.executable, "-m", "ruff", "check", ".")

    async def run_mypy(self) -> ExecResult:
        return await self._run(sys.executable, "-m", "mypy", ".", "--ignore-missing-imports")

    async def run_verification(self) -> ExecResult:
        """Run the workspace's real verification flow.

        CMake projects are verified with a clean build directory and tests
        explicitly enabled. Python projects keep the existing pytest/ruff/mypy
        checks.
        """
        if (Path(self.workspace) / "CMakeLists.txt").exists():
            return await self.run_cpp_verification()
        return await self.run_python_verification()

    async def run_python_verification(self) -> ExecResult:
        results = [
            await self.run_pytest(),
            await self.run_ruff(),
            await self.run_mypy(),
        ]
        for result in results:
            if not result.success:
                return result
        return _combine_results("python verification", results)

    async def run_cpp_verification(self) -> ExecResult:
        static_result = self._run_cpp_static_checks()
        if not static_result.success:
            return static_result

        with tempfile.TemporaryDirectory(prefix="agentdevos-cmake-") as build_dir:
            configure = await self._run(
                "cmake", "-S", ".", "-B", build_dir, "-DBUILD_TESTING=ON",
                timeout=300,
            )
            if not configure.success:
                return _annotate_network_failure(configure)

            build = await self._run("cmake", "--build", build_dir, timeout=600)
            if not build.success:
                return build

            tests = await self._run(
                "ctest", "--test-dir", build_dir, "--output-on-failure",
                timeout=300,
            )
            if _ctest_found_no_tests(tests):
                return ExecResult(
                    success=False,
                    command=tests.command,
                    stdout=(tests.stdout + "\nNo tests were discovered by ctest.").strip(),
                    stderr=tests.stderr,
                    exit_code=tests.exit_code or 1,
                )
            if not tests.success:
                return tests

            return _combine_results("cpp verification", [configure, build, tests])

    def _run_cpp_static_checks(self) -> ExecResult:
        workspace = Path(self.workspace)
        index = RepositoryIndex()
        index.scan(workspace)

        failures: list[str] = []
        for missing in index.missing_file_references(workspace):
            failures.append(f"CMake references missing file: {missing}")

        for test_file in _placeholder_test_files(workspace):
            failures.append(f"Placeholder test body: {test_file}")

        if failures:
            return ExecResult(
                success=False,
                command="static-cpp-checks",
                stdout="\n".join(failures),
                stderr="",
                exit_code=1,
            )

        return ExecResult(
            success=True,
            command="static-cpp-checks",
            stdout="ok",
            stderr="",
            exit_code=0,
        )


def _combine_results(command: str, results: list[ExecResult]) -> ExecResult:
    return ExecResult(
        success=all(r.success for r in results),
        command=command,
        stdout="\n".join(r.stdout for r in results if r.stdout).strip(),
        stderr="\n".join(r.stderr for r in results if r.stderr).strip(),
        exit_code=0 if all(r.success for r in results) else 1,
    )


def _placeholder_test_files(workspace: Path) -> list[str]:
    tests_dir = workspace / "tests"
    if not tests_dir.exists():
        return []

    placeholders: list[str] = []
    for test_file in sorted(tests_dir.rglob("*")):
        if test_file.suffix not in (".cpp", ".cc", ".cxx"):
            continue
        try:
            source = test_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        assertions = re.findall(r"\b(?:EXPECT|ASSERT)_[A-Z_]+\s*\((.*?)\)", source, flags=re.DOTALL)
        if not assertions:
            continue
        normalized = [_normalize_assertion(arg) for arg in assertions]
        if normalized and all(arg == "true" for arg in normalized):
            placeholders.append(test_file.relative_to(workspace).as_posix())
    return placeholders


def _normalize_assertion(assertion_arg: str) -> str:
    return re.sub(r"\s+", "", assertion_arg).strip().lower()


def _ctest_found_no_tests(result: ExecResult) -> bool:
    text = f"{result.stdout}\n{result.stderr}"
    return "No tests were found" in text or "No tests were discovered" in text


def _annotate_network_failure(result: ExecResult) -> ExecResult:
    text = f"{result.stdout}\n{result.stderr}".lower()
    network_markers = (
        "could not resolve host",
        "failed to connect",
        "connection refused",
        "timeout was reached",
        "fetchcontent",
        "download",
    )
    if not any(marker in text for marker in network_markers):
        return result
    note = (
        "\nDependency/network failure during verification. Configure HTTPS_PROXY/"
        "HTTP_PROXY/ALL_PROXY for dependency downloads and rerun verification."
    )
    return ExecResult(
        success=False,
        command=result.command,
        stdout=(result.stdout + note).strip(),
        stderr=result.stderr,
        exit_code=result.exit_code,
    )
