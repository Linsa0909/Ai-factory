"""Artifact models — typed outputs passed between pipeline stages.

TestArtifact is the key data structure for TEST → DEV artifact passthrough.
After the TEST task generates pytest files, its output is parsed into a
TestArtifact. The downstream DEV task receives the artifact summary so it
knows exactly which tests will run against its code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TestArtifact:
    """Parsed output from a TEST task, consumed by DEV task as context.

    Attributes:
        test_files: Relative paths to generated test files.
        test_functions: Names of test functions (e.g. test_create_user).
        test_contents: Generated test file contents keyed by relative path.
        api_contracts: API endpoints under test [{method, path}, ...].
    """

    # Not a pytest test class — suppresses collection warning.
    __test__ = False

    test_files: list[str] = field(default_factory=list)
    test_functions: list[str] = field(default_factory=list)
    test_contents: dict[str, str] = field(default_factory=dict)
    api_contracts: list[dict] = field(default_factory=list)

    def to_summary(self, max_chars_per_file: int = 4000) -> str:
        """Generate compact context text for the DEV task.

        The output is injected as Layer 3 of the ContextBuilder pipeline,
        between Design and Workspace Context.
        """
        if (
            not self.test_files
            and not self.test_functions
            and not self.test_contents
            and not self.api_contracts
        ):
            return ""

        lines: list[str] = [
            "## Tests That Will Run",
            "",
            "These tests have been generated and WILL be executed against your code.",
            "Make sure your implementation satisfies every contract below.",
            "",
        ]

        if self.test_files:
            lines.append("### Test Files")
            for path in self.test_files:
                lines.append(f"- `{path}`")
            lines.append("")

        if self.test_functions:
            lines.append("### Test Functions")
            for fn in self.test_functions:
                lines.append(f"- `{fn}`")

        if self.api_contracts:
            lines.append("")
            lines.append("### Expected API Contracts")
            for c in self.api_contracts:
                method = c.get("method", "GET")
                path = c.get("path", "/")
                lines.append(f"- `{method} {path}`")

        if self.test_contents:
            lines.append("")
            lines.append("### Test File Contents")
            for path, content in self.test_contents.items():
                snippet = content
                if len(snippet) > max_chars_per_file:
                    snippet = snippet[:max_chars_per_file].rstrip() + "\n# [...truncated]"
                lines.append(f"#### `{path}`")
                lines.append(f"```{_language_for_path(path)}")
                lines.append(snippet.rstrip())
                lines.append("```")

        return "\n".join(lines)

    # ── Factory methods ─────────────────────────────────────────

    @classmethod
    def from_agent_output(cls, agent_output: str, module: str = "") -> "TestArtifact":
        """Parse LLM agent output text to extract test metadata.

        Looks for test function definitions and API call / route decorator
        patterns in the raw agent output.
        """
        artifact = cls()

        test_func_re = re.compile(r"(?:async\s+)?def\s+(test_\w+)")
        api_re = re.compile(
            r"(?:client|self\.client)\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )
        router_re = re.compile(
            r"@router\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )

        for m in test_func_re.finditer(agent_output):
            artifact.test_functions.append(m.group(1))

        for file_path, content in _extract_fenced_files(agent_output).items():
            if _looks_like_test_file(file_path):
                artifact.test_files.append(file_path)
                artifact.test_contents[file_path] = content

        seen: set[tuple[str, str]] = set()
        for regex in (api_re, router_re):
            for m in regex.finditer(agent_output):
                pair = (m.group(1).upper(), m.group(2))
                if pair not in seen:
                    seen.add(pair)
                    artifact.api_contracts.append(
                        {"method": pair[0], "path": pair[1]}
                    )

        return artifact

    @classmethod
    def from_test_files(cls, test_dir: str | Path) -> "TestArtifact":
        """Parse actual test files on disk to extract test metadata.

        More reliable than from_agent_output() when test files have already
        been written to the workspace.
        """
        td = Path(test_dir)
        artifact = cls()
        if not td.exists():
            return artifact

        workspace = td.parent if td.name in {"tests", "__tests__"} else td
        return cls.from_workspace_files(
            workspace,
            [p.relative_to(workspace).as_posix() for p in _iter_test_files(td)],
        )

    @classmethod
    def from_workspace_files(
        cls,
        workspace: str | Path,
        relative_paths: list[str],
    ) -> "TestArtifact":
        """Parse selected test files already written inside a workspace."""
        root = Path(workspace)
        artifact = cls()
        test_func_re = re.compile(r"(?:async\s+)?def\s+(test_\w+)")
        js_test_re = re.compile(r"\b(?:test|it)\s*\(\s*['\"]([^'\"]+)['\"]")
        gtest_re = re.compile(
            r"\bTEST(?:_F|_P)?\s*\(\s*([A-Za-z_]\w*)\s*,\s*([A-Za-z_]\w*)\s*\)"
        )
        api_re = re.compile(
            r"(?:client|self\.client)\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )
        router_re = re.compile(
            r"@router\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )

        seen_contracts: set[tuple[str, str]] = set()
        for rel in sorted(dict.fromkeys(_to_posix_path(path) for path in relative_paths)):
            if not _looks_like_test_file(rel):
                continue
            test_file = root / rel
            if not test_file.exists() or not test_file.is_file():
                continue
            artifact.test_files.append(rel)
            try:
                content = test_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            artifact.test_contents[rel] = content

            for m in test_func_re.finditer(content):
                artifact.test_functions.append(m.group(1))
            for m in js_test_re.finditer(content):
                artifact.test_functions.append(m.group(1))
            for m in gtest_re.finditer(content):
                artifact.test_functions.append(f"{m.group(1)}.{m.group(2)}")

            for regex in (api_re, router_re):
                for m in regex.finditer(content):
                    pair = (m.group(1).upper(), m.group(2))
                    if pair not in seen_contracts:
                        seen_contracts.add(pair)
                        artifact.api_contracts.append(
                            {"method": pair[0], "path": pair[1]}
                        )

        return artifact


def _iter_test_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for pattern in ("test_*.py", "test_*.cpp", "test_*.cc", "*.test.ts", "*.test.tsx", "*.spec.ts", "*.spec.tsx"):
        files.extend(root.rglob(pattern))
    return sorted(set(files))


def _looks_like_test_file(path: str) -> bool:
    normalized = _to_posix_path(path)
    name = Path(normalized).name
    return (
        "/tests/" in f"/{normalized}"
        or "/__tests__/" in f"/{normalized}"
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
    )


def _language_for_path(path: str) -> str:
    suffix = Path(path).suffix
    return {
        ".py": "python",
        ".cpp": "cpp",
        ".cc": "cpp",
        ".cxx": "cpp",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "jsx",
    }.get(suffix, "")


def _extract_fenced_files(agent_output: str) -> dict[str, str]:
    files: dict[str, str] = {}
    pattern = re.compile(r"```[A-Za-z0-9_+.#-]+:([^\s\n]+)\s*\n(.*?)```", re.DOTALL)
    for m in pattern.finditer(agent_output):
        files[_to_posix_path(m.group(1).strip())] = m.group(2).strip()
    return files


def _to_posix_path(path: str) -> str:
    return path.replace("\\", "/")
