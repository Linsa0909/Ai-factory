"""Context builder — 4-layer context for AI agent tasks.

Layer 1: Requirement (docs/requirement.md)
Layer 2: Design (docs/design.md)
Layer 3: Test Artifact (test_summary — TEST → DEV passthrough)
Layer 4: Workspace Context (RepositoryIndex — symbols, tree, nearby modules)

For frontend tasks, Profile + Available Components are injected at the TOP
of the prompt to enforce design consistency and component reuse.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_runtime.repository_index import RepositoryIndex

logger = logging.getLogger(__name__)


class ContextBuilder:
    """Build layered context for AI agent tasks.

    Parameters:
        workspace: Project root directory.
        profiles_dir: Path to design profile templates.
        repo_index: Optional RepositoryIndex for symbol-aware context (P0).
    """

    def __init__(
        self,
        workspace: str | Path,
        profiles_dir: str | Path = "",
        repo_index: RepositoryIndex | None = None,
    ):
        self.workspace = Path(workspace)
        self.profiles_dir = (
            Path(profiles_dir)
            if profiles_dir
            else Path(__file__).parent.parent / "profiles"
        )
        self._repo_index = repo_index

    def build(
        self,
        task_type: str = "",
        module: str = "",
        failures: list[str] | None = None,
        profile: str = "",
        test_summary: str = "",
    ) -> str:
        """Build context string for a task.

        Layers are assembled in priority order:

        0. Profile Context (frontend only — design rules + MUST/FORBIDDEN)
        1. Requirement (docs/requirement.md, truncated)
        2. Design (docs/design.md, truncated)
        3. Test Artifact (test_summary — API contracts the DEV must satisfy)
        4. Workspace Context (RepositoryIndex — project structure + symbols)
        5. Recent Failures (for fix/retry context)

        Parameters:
            task_type: Task type string (e.g. "dev", "testgen", "page-dev").
            module: App module name for scoped context (e.g. "user").
            failures: Recent failure messages for retry context.
            profile: Design profile name for frontend tasks.
            test_summary: Pre-formatted test artifact summary (TEST→DEV).
        """
        parts: list[str] = []

        is_frontend = task_type in (
            "ui-design", "component-test", "page-dev", "e2e-test",
        )

        # ── Layer 0: Profile Context (frontend only) ─────────────
        if is_frontend and profile:
            profile_ctx = self._build_profile_context(profile)
            if profile_ctx:
                parts.append(profile_ctx)

            components_ctx = self._build_components_context(profile)
            if components_ctx:
                parts.append(components_ctx)

        # ── Layer 1: Requirement ─────────────────────────────────
        req = self._read_doc("requirement.md", max_words=800)
        if req:
            parts.append(f"## Requirement\n\n{req}")

        # ── Layer 2: Design ──────────────────────────────────────
        design = self._read_doc("design.md", max_words=800)
        if design:
            parts.append(f"## Design\n\n{design}")

        # ── Layer 3: Test Artifact (TEST → DEV passthrough) ─────
        if test_summary:
            parts.append(test_summary)

        # ── Layer 4: Workspace Context (RepositoryIndex) ─────────
        if self._repo_index is not None and module:
            ws_ctx = self._build_workspace_context(module)
            if ws_ctx:
                parts.append(ws_ctx)

        # ── Recent Failures ──────────────────────────────────────
        if failures:
            parts.append("## Recent Failures\n")
            for f in failures[-3:]:
                parts.append(f"- {f}")

        return "\n\n".join(parts)

    # ── Layer 4: Workspace Context ───────────────────────────────

    def _build_workspace_context(self, module: str) -> str:
        """Build workspace context from RepositoryIndex.

        Includes three sections when data is available:
        1. Project tree (directory structure)
        2. Module symbols (classes, functions, routes in the target module)
        3. Nearby symbols (sibling module summaries)
        """
        assert self._repo_index is not None  # guarded by caller
        lines: list[str] = ["## Workspace Context", ""]

        tree = self._repo_index.project_tree(str(self.workspace))
        if tree:
            lines.append(tree)
            lines.append("")

        summary = self._repo_index.summary_for_module(module)
        if summary:
            lines.append(summary)
            lines.append("")

        nearby = self._repo_index.summary_nearby(module)
        if nearby:
            lines.append(nearby)
            lines.append("")

        # Only return if we have more than the header
        if len(lines) > 2:
            return "\n".join(lines)
        return ""

    # ── Layer 0: Profile ─────────────────────────────────────────

    def _build_profile_context(self, profile_name: str) -> str:
        """Build the PROFILE SUMMARY block injected at prompt top."""
        profile_path = self.profiles_dir / profile_name
        if not profile_path.exists():
            logger.warning("Profile not found: %s", profile_path)
            return ""

        lines: list[str] = []
        lines.append("## \u26a0\ufe0f DESIGN PROFILE: " + profile_name)
        lines.append("")
        lines.append("You MUST follow this design profile. Do NOT deviate.")

        pf = profile_path / "profile.json"
        if pf.exists():
            try:
                data = json.loads(pf.read_text())
                lines.append("")
                lines.append("### Profile Summary")
                lines.append(f"- **Theme:** {data.get('theme', 'dark')}")
                lines.append(f"- **Font:** {data.get('font', 'Geist')}")
                lines.append(
                    f"- **Primary:** {data.get('colors', {}).get('foreground', '#fafafa')}"
                )
                lines.append(
                    f"- **Accent:** {data.get('colors', {}).get('accent', '#6366f1')}"
                )
                rules = data.get("rules", {})
                forbidden = [k for k, v in rules.items() if v is False]
                if forbidden:
                    lines.append(f"- **Forbidden:** {', '.join(forbidden)}")
                required = [k for k, v in rules.items() if v is True]
                if required:
                    lines.append(f"- **Required:** {', '.join(required)}")
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning("Failed to parse profile.json: %s", e)

        ds = profile_path / "design-system.md"
        if ds.exists():
            text = ds.read_text()
            summary_lines = []
            for line in text.splitlines():
                if line.startswith("## "):
                    summary_lines.append(line)
                elif summary_lines and line.startswith("- "):
                    summary_lines.append(line)
            if summary_lines:
                lines.append("")
                lines.append("### Design Rules")
                lines.extend(summary_lines[:30])

        cr = profile_path / "component-rules.md"
        if cr.exists():
            text = cr.read_text()
            must_section = False
            forbid_section = False
            must_lines: list[str] = []
            forbid_lines: list[str] = []
            for line in text.splitlines():
                ll = line.strip()
                if "Mandatory" in ll or ll.startswith("## Mandatory"):
                    must_section = True
                    forbid_section = False
                    continue
                if "Forbidden" in ll or ll.startswith("## Forbidden"):
                    forbid_section = True
                    must_section = False
                    continue
                if ll.startswith("##") or ll.startswith("#"):
                    must_section = False
                    forbid_section = False
                if must_section and ll.startswith(("-", "1.", "2.")):
                    must_lines.append(ll)
                if forbid_section and ll.startswith("-"):
                    forbid_lines.append(ll)
            if must_lines:
                lines.append("")
                lines.append("### MANDATORY")
                lines.extend(must_lines[:15])
            if forbid_lines:
                lines.append("")
                lines.append("### FORBIDDEN")
                lines.extend(forbid_lines[:10])

        lines.append("")
        return "\n".join(lines)

    # ── Layer 0: Available Components ────────────────────────────

    def _build_components_context(self, profile_name: str) -> str:
        """Generate AVAILABLE COMPONENTS list and reuse mandate."""
        comp_dir = self.profiles_dir / profile_name / "components"
        if not comp_dir.exists():
            return ""

        components = sorted(
            f.stem
            for f in comp_dir.iterdir()
            if f.suffix == ".tsx" and not f.name.startswith("_")
        )
        if not components:
            return ""

        lines: list[str] = []
        lines.append(
            "## \u26a0\ufe0f AVAILABLE COMPONENTS (MUST reuse \u2014 do NOT recreate)"
        )
        lines.append("")
        lines.append("These components ALREADY EXIST in the project.")
        lines.append(
            'Use them directly: `import { X } from "@/components/ui/X"`'
        )
        lines.append("")
        lines.append("### Component List")
        for c in components:
            lines.append(f"- **{c}**")
        lines.append("")
        lines.append("### USAGE RULES")
        lines.append(
            "1. **Use existing components first** \u2014 do NOT write a new Button, Card, Input, etc."
        )
        lines.append(
            "2. If a component exists here, import it \u2014 never redefine it"
        )
        lines.append(
            "3. You MAY create new components only for business-specific UI not covered above"
        )
        lines.append("4. Every page MUST be wrapped in `<PageShell>`")
        lines.append("5. Every content block MUST use `<Card>`")
        lines.append("6. Every empty list MUST use `<EmptyState>`")
        lines.append("7. Every table MUST use `<DataTable>`")
        lines.append("")
        return "\n".join(lines)

    # ── Document Helpers ─────────────────────────────────────────

    def _read_doc(self, doc_name: str, max_words: int = 800) -> str:
        doc_path = self.workspace / "docs" / doc_name
        if not doc_path.exists():
            return ""
        try:
            content = doc_path.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("Failed to read %s: %s", doc_path, exc)
            return ""
        words = content.split()
        if len(words) > max_words:
            content = " ".join(words[:max_words]) + "\n\n[...truncated]"
        return content
