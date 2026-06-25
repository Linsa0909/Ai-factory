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
        api_contracts: API endpoints under test [{method, path}, ...].
    """

    # Not a pytest test class — suppresses collection warning.
    __test__ = False

    test_files: list[str] = field(default_factory=list)
    test_functions: list[str] = field(default_factory=list)
    api_contracts: list[dict] = field(default_factory=list)

    def to_summary(self) -> str:
        """Generate compact context text for the DEV task.

        The output is injected as Layer 3 of the ContextBuilder pipeline,
        between Design and Workspace Context.
        """
        if not self.test_functions and not self.api_contracts:
            return ""

        lines: list[str] = [
            "## Tests That Will Run",
            "",
            "These tests have been generated and WILL be executed against your code.",
            "Make sure your implementation satisfies every contract below.",
            "",
        ]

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

        test_func_re = re.compile(r"(?:async\s+)?def\s+(test_\w+)")
        api_re = re.compile(
            r"(?:client|self\.client)\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )
        router_re = re.compile(
            r"@router\.(get|post|put|delete|patch)\s*\(\s*['\"]"
            r"([^'\"]+)['\"]"
        )

        for test_file in sorted(td.rglob("test_*.py")):
            rel = str(test_file.relative_to(td.parent) if td.parent != td else test_file)
            artifact.test_files.append(rel)
            try:
                content = test_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            for m in test_func_re.finditer(content):
                artifact.test_functions.append(m.group(1))

            seen: set[tuple[str, str]] = set()
            for regex in (api_re, router_re):
                for m in regex.finditer(content):
                    pair = (m.group(1).upper(), m.group(2))
                    if pair not in seen:
                        seen.add(pair)
                        artifact.api_contracts.append(
                            {"method": pair[0], "path": pair[1]}
                        )

        return artifact
