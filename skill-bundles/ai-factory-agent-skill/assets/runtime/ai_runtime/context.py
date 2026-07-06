"""Context builder — 4-layer context for AI agent tasks.

Layer 1: Requirement (docs/requirement.md)
Layer 2: Agent Artifacts (REQ/DESIGN outputs from previous tasks)
Layer 3: Design (docs/design.md)
Layer 4: Test Artifact (test_summary — TEST → DEV passthrough)
Layer 5: Workspace Context (RepositoryIndex — symbols, tree, nearby modules)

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
        submitted_requirement: str = "",
        upstream_agent_context: str = "",
        test_summary: str = "",
        read_code_report: str = "",
    ) -> str:
        """Build context string for a task.

        Layers are assembled in priority order:

        0. Profile Context (frontend only — design rules + MUST/FORBIDDEN)
        1. Submitted Requirement (runtime submit text, if provided)
        2. Requirement (docs/requirement.md, truncated)
        3. Design (docs/design.md, truncated)
        4. Upstream Agent Artifacts (REQ/DESIGN/UI-DESIGN outputs)
        5. Test Artifact (test_summary — tests the DEV must satisfy)
        6. Workspace Context (RepositoryIndex — project structure + symbols)
        7. Recent Failures (for fix/retry context)

        Parameters:
            task_type: Task type string (e.g. "dev", "testgen", "page-dev").
            module: App module name for scoped context (e.g. "user").
            failures: Recent failure messages for retry context.
            profile: Design profile name for frontend tasks.
            submitted_requirement: Requirement text passed to runtime.submit().
            upstream_agent_context: Previous agent outputs selected by AIRuntime.
            test_summary: Pre-formatted test artifact summary (TEST→DEV).
            read_code_report: Pre-formatted project analysis from read-code.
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

        # ── Layer 1: Submitted Requirement ───────────────────────
        if submitted_requirement:
            parts.append(f"## Submitted Requirement\n\n{submitted_requirement}")

        # ── Layer 2: Requirement ─────────────────────────────────
        req = self._read_doc(("docs/requirement.md", "requirement.md"), max_words=800)
        if req:
            parts.append(f"## Requirement\n\n{req}")

        # ── Layer 3: Design ──────────────────────────────────────
        design = self._read_doc(("docs/design.md", "design/design.md"), max_words=800)
        if design:
            parts.append(f"## Design\n\n{design}")

        # ── Layer 4: Upstream Agent Artifacts ────────────────────
        if upstream_agent_context:
            parts.append(upstream_agent_context)

        # ── Layer 5: Read-Code report ────────────────────────────
        if read_code_report:
            parts.append(read_code_report)

        # ── Layer 6: Test Artifact (TEST → DEV passthrough) ─────
        if test_summary:
            parts.append(test_summary)

        # ── Layer 7: Workspace Context (RepositoryIndex) ─────────
        if self._repo_index is not None and module:
            ws_ctx = self._build_workspace_context(module, query_text=req)
            if ws_ctx:
                parts.append(ws_ctx)

        # ── Recent Failures ──────────────────────────────────────
        if failures:
            parts.append("## Recent Failures\n")
            for f in failures[-3:]:
                parts.append(f"- {f}")

        return "\n\n".join(parts)

    # ── Layer 4: Workspace Context ───────────────────────────────

    def _build_workspace_context(
        self, module: str, query_text: str = "", max_tokens: int = 3000
    ) -> str:
        """Build workspace context using relevance-based retrieval.

        1. Project tree (compact scan of app/ directory)
        2. Relevant symbols (ranked by keyword overlap with requirement)
        3. Module-specific symbols (only if not already covered by #2)
        4. Call chains for key functions in the target module

        Total output is capped at *max_tokens* (approximate word count).
        """
        assert self._repo_index is not None  # guarded by caller
        lines: list[str] = ["## Workspace Context", ""]
        token_budget = max_tokens

        # 1. Compact project tree
        tree = self._repo_index.project_tree(str(self.workspace))
        if tree:
            tree_lines = tree.split("\n")
            # Limit tree to ~20 lines
            if len(tree_lines) > 22:
                tree = "\n".join(tree_lines[:20] + ["  ... (truncated)", "```"])
            lines.append(tree)
            lines.append("")
            token_budget -= len(tree.split())

        # 2. Relevance-ranked symbols from requirement text
        if query_text:
            relevant = self._repo_index.search_relevant(
                query_text, module, max_tokens=min(token_budget, 1500)
            )
            if relevant:
                lines.append(relevant)
                lines.append("")
                token_budget -= len(relevant.split())

        # 3. Module-specific symbols as fallback
        if token_budget > 200:
            summary = self._repo_index.summary_for_module(module)
            if summary:
                # Only include symbols NOT already covered by relevance search
                summary_lines = summary.split("\n")
                trimmed = summary_lines[:25]  # max 25 lines
                module_text = "\n".join(trimmed)
                lines.append(module_text)
                lines.append("")
                token_budget -= len(module_text.split())

        # 4. Call chains for key functions (compact)
        if token_budget > 100:
            call_lines: list[str] = []
            for sym in self._repo_index.query_module(module):
                if sym.kind in ("function", "async_func"):
                    chain = self._repo_index.call_chain(sym.name, max_depth=2)
                    if chain and len(chain.split("\n")) >= 2:
                        call_lines.append(f"`{sym.name}()` calls:")
                        call_lines.append("```")
                        call_lines.append(chain)
                        call_lines.append("```")
                        call_lines.append("")
                        if len("\n".join(call_lines).split()) > min(token_budget, 400):
                            break
            if call_lines:
                lines.append("### Call Relationships")
                lines.extend(call_lines)
                lines.append("")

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

    def _read_doc(self, doc_paths: str | tuple[str, ...], max_words: int = 800) -> str:
        candidates = (doc_paths,) if isinstance(doc_paths, str) else doc_paths
        doc_path = next((self.workspace / rel for rel in candidates if (self.workspace / rel).exists()), None)
        if doc_path is None:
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
