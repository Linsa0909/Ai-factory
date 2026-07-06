"""Patch scope validation — prevent AI from touching forbidden files."""

from fnmatch import fnmatch
from pathlib import Path


def validate_patch_scope(
    changed_files: list[str],
    allowed_patterns: list[str],
    forbidden_patterns: list[str] | None = None,
    workspace: str = "",
) -> tuple[bool, list[str]]:
    """
    Check whether changed files are within allowed scope.
    Returns (is_valid, [violations]).

    Forbidden patterns take priority over allowed patterns.
    """
    violations: list[str] = []
    w = Path(workspace).resolve() if workspace else None

    for f in changed_files:
        path = Path(f)
        if w and path.is_absolute():
            try:
                rel = str(path.resolve().relative_to(w))
            except ValueError:
                rel = f
        else:
            rel = f

        forbidden_hit = False
        if forbidden_patterns:
            for fb in forbidden_patterns:
                if fnmatch(rel, fb):
                    violations.append(f"{rel} (matches forbidden: {fb})")
                    forbidden_hit = True
                    break
        if forbidden_hit:
            continue

        matched = any(fnmatch(rel, pat) for pat in allowed_patterns)
        if not matched:
            violations.append(f"{rel} (not in allowed scope)")

    return len(violations) == 0, violations
