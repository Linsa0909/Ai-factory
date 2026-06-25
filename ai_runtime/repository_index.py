"""Repository Index — scan project and build symbol table for Agent context.

Enables the Agent to see what classes, functions, routes, and components
already exist in the project, so it stops guessing and starts using real symbols.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SymbolInfo:
    """A single code symbol found during scanning."""

    name: str
    kind: str  # class | function | async_func | route | component | interface | const
    file: str  # relative path from workspace root
    line: int
    signature: str  # compact one-line representation
    module: str = ""  # which app module this belongs to (e.g. "user")

    def to_summary_line(self) -> str:
        """Single-line text representation for context injection."""
        return f"{self.signature}  — {self.file}:{self.line}"


class RepositoryIndex:
    """Scanned symbol table for the entire project workspace.

    Usage::

        index = RepositoryIndex()
        index.scan("/path/to/workspace")

        # Query
        symbols = index.query("User")

        # Context for DEV task
        text = index.summary_for_module("user")
    """

    def __init__(self) -> None:
        self._symbols: list[SymbolInfo] = []
        self._by_name: dict[str, list[SymbolInfo]] = {}
        self._by_file: dict[str, list[SymbolInfo]] = {}
        self._by_module: dict[str, list[SymbolInfo]] = {}

    # ── Public API ──────────────────────────────────────────────

    def scan(self, workspace: str | Path) -> None:
        """Scan the workspace for Python and TypeScript symbols."""
        ws = Path(workspace)
        self._symbols.clear()
        self._by_name.clear()
        self._by_file.clear()
        self._by_module.clear()

        backend = ws / "backend"
        if backend.exists():
            self._scan_python(backend, ws)

        frontend_src = ws / "frontend" / "src"
        if frontend_src.exists():
            self._scan_typescript(frontend_src, ws)

    def query(self, name: str) -> list[SymbolInfo]:
        """Find symbols by exact name match."""
        return self._by_name.get(name, [])

    def query_module(self, module: str) -> list[SymbolInfo]:
        """Get all symbols belonging to a specific module."""
        return self._by_module.get(module, [])

    def summary_for_module(self, module: str) -> str:
        """Generate compact context text listing symbols in *module*."""
        own = self._by_module.get(module, [])
        if not own:
            return ""

        lines: list[str] = [f"### Symbols in {module}/"]
        for sym in own:
            prefix = _kind_prefix(sym.kind)
            lines.append(f"{prefix} {sym.to_summary_line()}")
        return "\n".join(lines)

    def summary_nearby(self, module: str, max_modules: int = 3) -> str:
        """Compact context for sibling modules (shared parent directory)."""
        nearby = self._nearby_modules(module)
        if not nearby:
            return ""

        lines: list[str] = ["### Nearby Modules"]
        count = 0
        for mod in nearby:
            if count >= max_modules:
                break
            syms = self._by_module.get(mod, [])
            if syms:
                lines.append(f"#### {mod}/")
                for sym in syms[:10]:
                    prefix = _kind_prefix(sym.kind)
                    lines.append(f"{prefix} {sym.to_summary_line()}")
                count += 1
        return "\n".join(lines)

    def project_tree(self, workspace: str | Path) -> str:
        """Generate a compact project tree (backend/ only, ≤3 levels)."""
        ws = Path(workspace)
        backend = ws / "backend"
        if not backend.exists():
            return ""

        lines: list[str] = ["### Project Structure", "```"]
        _render_tree(backend, ws, lines, prefix="", max_depth=4)
        lines.append("```")
        return "\n".join(lines)

    def all_symbols(self) -> list[SymbolInfo]:
        return list(self._symbols)

    def __len__(self) -> int:
        return len(self._symbols)

    # ── Python Scanning ─────────────────────────────────────────

    def _scan_python(self, root: Path, workspace: Path) -> None:
        for py_file in sorted(root.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            if any(p.startswith(".") for p in py_file.parts):
                continue

            try:
                source = py_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue

            rel_path = str(py_file.relative_to(workspace))
            module = _infer_module(rel_path)
            self._extract_python_symbols(tree, rel_path, module)

    def _extract_python_symbols(
        self, tree: ast.AST, rel_path: str, module: str
    ) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                sym = _class_symbol(node, rel_path, module)
                self._add(sym)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_"):
                    continue
                sym = _function_symbol(node, rel_path, module)
                self._add(sym)
                # Also extract route decorators on this function
                for method, path in _extract_routes(node):
                    self._add(SymbolInfo(
                        name=f"{method} {path}",
                        kind="route",
                        file=rel_path,
                        line=node.lineno,
                        signature=f"{method} {path}",
                        module=module,
                    ))

    # ── TypeScript Scanning ─────────────────────────────────────

    _TS_PATTERNS: list[tuple[re.Pattern, str]] = [
        (re.compile(r"export\s+default\s+function\s+(\w+)"), "component"),
        (re.compile(r"export\s+(?:async\s+)?function\s+(\w+)"), "function"),
        (re.compile(r"export\s+const\s+(\w+)"), "const"),
        (re.compile(r"export\s+(?:interface|type)\s+(\w+)"), "interface"),
    ]

    def _scan_typescript(self, root: Path, workspace: Path) -> None:
        for ts_file in sorted(root.rglob("*.ts")) + sorted(root.rglob("*.tsx")):
            if "__pycache__" in ts_file.parts or "node_modules" in ts_file.parts:
                continue
            try:
                source = ts_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            rel_path = str(ts_file.relative_to(workspace))
            for pattern, kind in self._TS_PATTERNS:
                for m in pattern.finditer(source):
                    name = m.group(1)
                    self._add(SymbolInfo(
                        name=name,
                        kind=kind,
                        file=rel_path,
                        line=0,
                        signature=f"{'component ' if kind == 'component' else ''}{name}",
                        module="",
                    ))

    # ── Internal Helpers ────────────────────────────────────────

    def _add(self, sym: SymbolInfo) -> None:
        self._symbols.append(sym)
        self._by_name.setdefault(sym.name, []).append(sym)
        self._by_file.setdefault(sym.file, []).append(sym)
        if sym.module:
            self._by_module.setdefault(sym.module, []).append(sym)

    def _nearby_modules(self, module: str) -> list[str]:
        """Return sibling module names that share the same parent directory."""
        siblings: set[str] = set()
        own = self._by_module.get(module, [])
        if not own:
            return []

        # Determine the parent directory of the module
        own_parts = Path(own[0].file).parts
        try:
            idx = own_parts.index(module)
            parent = str(Path(*own_parts[:idx]))
        except (ValueError, IndexError):
            return []

        for sym in self._symbols:
            if sym.module and sym.module != module and parent in sym.file:
                siblings.add(sym.module)
        return sorted(siblings)


# ── AST Helpers (module-level, no state) ────────────────────────


def _infer_module(rel_path: str) -> str:
    """Infer app module name from file path.

    backend/app/user/models.py  →  user
    backend/app/auth/jwt.py     →  auth
    """
    parts = Path(rel_path).parts
    try:
        app_idx = parts.index("app")
        if app_idx + 1 < len(parts):
            return parts[app_idx + 1]
    except ValueError:
        pass
    return ""


def _class_symbol(node: ast.ClassDef, rel_path: str, module: str) -> SymbolInfo:
    bases = [_name_of(b) for b in node.bases]
    if bases:
        sig = f"class {node.name}({', '.join(bases)})"
    else:
        sig = f"class {node.name}"
    return SymbolInfo(
        name=node.name, kind="class", file=rel_path,
        line=node.lineno, signature=sig, module=module,
    )


def _function_symbol(
    node: ast.FunctionDef | ast.AsyncFunctionDef, rel_path: str, module: str
) -> SymbolInfo:
    is_async = isinstance(node, ast.AsyncFunctionDef)
    args = _format_args(node.args)
    sig = f"{'async ' if is_async else ''}def {node.name}({args})"
    if node.returns:
        sig += f" -> {ast.unparse(node.returns)}"
    return SymbolInfo(
        name=node.name,
        kind="async_func" if is_async else "function",
        file=rel_path, line=node.lineno, signature=sig, module=module,
    )


def _extract_routes(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[str, str]]:
    """Extract (METHOD, path) from FastAPI-style route decorators.

    Detects patterns like @router.get("/users"), @app.post("/items").
    """
    routes: list[tuple[str, str]] = []
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        if not isinstance(decorator.func, ast.Attribute):
            continue
        method = decorator.func.attr.upper()
        if method not in ("GET", "POST", "PUT", "DELETE", "PATCH"):
            continue
        obj_name = _name_of(decorator.func.value)
        if obj_name not in ("router", "app", "api_router"):
            continue
        if decorator.args:
            path = _constant_value(decorator.args[0])
            routes.append((method, path))
    return routes


def _name_of(node: ast.expr) -> str:
    """Get a readable name from an AST expression node."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ast.unparse(node)


def _constant_value(node: ast.expr) -> str:
    """Extract a string value from a constant AST node."""
    if isinstance(node, ast.Constant):
        return str(node.value)
    return ast.unparse(node)


def _format_args(args: ast.arguments) -> str:
    """Format function arguments as a compact string."""
    parts: list[str] = []
    for arg in args.args:
        s = arg.arg
        if arg.annotation:
            s += f": {ast.unparse(arg.annotation)}"
        parts.append(s)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    for arg in args.kwonlyargs:
        s = arg.arg
        if arg.annotation:
            s += f": {ast.unparse(arg.annotation)}"
        parts.append(s)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def _kind_prefix(kind: str) -> str:
    """Compact prefix for symbol kind in context output."""
    return {
        "class": "C", "function": "F", "async_func": "AF",
        "route": "R", "component": "CMP", "interface": "I", "const": "V",
    }.get(kind, "?")


def _render_tree(
    dir_path: Path, root: Path, lines: list[str], prefix: str, max_depth: int,
) -> None:
    """Render a directory tree as indented text, limited to *max_depth* levels."""
    if max_depth <= 0:
        return

    try:
        entries = sorted(
            e for e in dir_path.iterdir()
            if not e.name.startswith(".") and e.name != "__pycache__"
        )
    except (OSError, PermissionError):
        return

    for i, entry in enumerate(entries):
        is_last = i == len(entries) - 1
        connector = "\u2514\u2500\u2500 " if is_last else "\u251c\u2500\u2500 "
        if entry.is_dir():
            lines.append(f"{prefix}{connector}{entry.name}/")
            extension = "    " if is_last else "\u2502   "
            _render_tree(entry, root, lines, prefix + extension, max_depth - 1)
        elif entry.suffix in (".py", ".ts", ".tsx", ".js", ".css"):
            lines.append(f"{prefix}{connector}{entry.name}")
