"""Repository Index — scan project and build symbol table for Agent context.

Enables the Agent to see what classes, functions, routes, and components
already exist in the project, so it stops guessing and starts using real symbols.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_CPP_EXTS = (".h", ".hpp", ".hh", ".hxx", ".cpp", ".cc", ".cxx", ".c")
_CMAKE_REF_RE = re.compile(
    r"(?P<path>[A-Za-z0-9_./-]+\.(?:hpp|hxx|hh|cpp|cxx|cc|h|c))\b"
)
_CPP_FUNCTION_RE = re.compile(
    r"\s*(?:[A-Za-z_][\w:<>~*&,\s]+\s+)+(?P<name>[A-Za-z_]\w*)"
    r"\s*\([^;{}]*\)\s*(?:const\s*)?(?:[;{])"
)
_CPP_CONTROL_WORDS = {"if", "for", "while", "switch", "return", "sizeof"}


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
        # Call graph: function_name -> [called_function_names]
        self._call_graph: dict[str, list[str]] = {}
        # Import graph: file_path -> [(module_name, imported_names)]
        self._imports: dict[str, list[tuple[str, list[str]]]] = {}
        # CMake file references discovered during scan.
        self._cmake_refs: list[str] = []

    # ── Public API ──────────────────────────────────────────────

    def scan(self, workspace: str | Path) -> None:
        """Scan the workspace for Python and TypeScript symbols."""
        ws = Path(workspace)
        self._symbols.clear()
        self._by_name.clear()
        self._by_file.clear()
        self._by_module.clear()
        self._call_graph.clear()
        self._imports.clear()
        self._cmake_refs.clear()

        for src_dir in ("backend", "app"):
            d = ws / src_dir
            if d.exists():
                self._scan_python(d, ws)

        frontend_src = ws / "frontend" / "src"
        if frontend_src.exists():
            self._scan_typescript(frontend_src, ws)

        for src_dir in ("include", "src", "tests"):
            d = ws / src_dir
            if d.exists():
                self._scan_cpp(d, ws)

        self._scan_cmake(ws)

    def query(self, name: str) -> list[SymbolInfo]:
        """Find symbols by exact name match."""
        return self._by_name.get(name, [])

    def query_module(self, module: str) -> list[SymbolInfo]:
        """Get all symbols belonging to a specific module."""
        own = self._by_module.get(module, [])
        if own:
            return own
        normalized = module.replace("-", "_")
        return self._by_module.get(normalized, [])

    def summary_for_module(self, module: str) -> str:
        """Generate compact context text listing symbols in *module*."""
        own = self.query_module(module)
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
        """Generate a compact project tree (app/ or backend/, ≤4 levels)."""
        ws = Path(workspace)
        src_dir = ws / "app"
        if not src_dir.exists():
            src_dir = ws / "backend"
        if src_dir.exists():
            app_lines: list[str] = ["### Project Structure", "```"]
            _render_tree(src_dir, ws, app_lines, prefix="", max_depth=4)
            app_lines.append("```")
            return "\n".join(app_lines)

        cpp_roots = [
            item for item in (
                ws / "CMakeLists.txt",
                ws / "include",
                ws / "src",
                ws / "tests",
            )
            if item.exists()
        ]
        if not cpp_roots:
            return ""

        cpp_lines: list[str] = ["### Project Structure", "```"]
        _render_selected_tree(cpp_roots, ws, cpp_lines, max_depth=3)
        cpp_lines.append("```")
        return "\n".join(cpp_lines)

    def all_symbols(self) -> list[SymbolInfo]:
        return list(self._symbols)

    def __len__(self) -> int:
        return len(self._symbols)

    # ── Call Graph ───────────────────────────────────────────

    def callees_of(self, func_name: str) -> list[str]:
        """Return functions called by *func_name*."""
        return list(dict.fromkeys(self._call_graph.get(func_name, [])))

    def callers_of(self, func_name: str) -> list[str]:
        """Return functions that call *func_name*."""
        return [n for n, callees in self._call_graph.items() if func_name in callees]

    def call_chain(self, func_name: str, max_depth: int = 3) -> str:
        """Return a compact call-chain summary for *func_name*."""
        seen: set[str] = set()
        lines: list[str] = []

        def _walk(name: str, depth: int, prefix: str) -> None:
            if depth > max_depth or name in seen:
                return
            seen.add(name)
            lines.append(f"{prefix}{name}()")
            callees = self.callees_of(name)
            for i, c in enumerate(callees):
                is_last = i == len(callees) - 1
                connector = "└── " if is_last else "├── "
                _walk(c, depth + 1, prefix + connector)

        _walk(func_name, 1, "")
        return "\n".join(lines) if lines else ""

    # ── Relevance Search ─────────────────────────────────────

    def search_relevant(
        self, query_text: str, module: str, max_tokens: int = 2000
    ) -> str:
        """Return context text with symbols most relevant to *query_text*.

        Relevance is scored by keyword overlap between query terms and symbol
        name/signature. Results are capped at *max_tokens* (estimated by
        word count × 1.3 for token approximation).
        """
        terms = _extract_terms(query_text)
        if not terms:
            return ""

        # Score all symbols against query terms
        scored: list[tuple[int, SymbolInfo]] = []
        for sym in self._symbols:
            score = _relevance_score(sym, terms)
            if score > 0:
                scored.append((score, sym))

        # Sort by score desc, then by kind priority
        kind_order = {"route": 0, "class": 1, "function": 2, "async_func": 3}
        scored.sort(key=lambda x: (-x[0], kind_order.get(x[1].kind, 9)))

        # Build output within token budget
        token_estimate = 0
        lines: list[str] = []
        seen: set[str] = set()

        for score, sym in scored:
            if token_estimate >= max_tokens:
                break
            key = f"{sym.name}:{sym.file}"
            if key in seen:
                continue
            seen.add(key)

            prefix = _kind_prefix(sym.kind)
            line = f"{prefix} {sym.to_summary_line()}"
            # Show call chain for functions
            if sym.kind in ("function", "async_func") and sym.name in self._call_graph:
                callees = self.callees_of(sym.name)
                if callees:
                    line += f"  → calls: {', '.join(callees[:5])}"

            lines.append(line)
            token_estimate += len(line.split()) + 4  # approximate

        if not lines:
            return ""

        return "### Relevant Symbols\n" + "\n".join(lines)

    def import_summary(self, file_path: str) -> str:
        """Return a compact summary of what *file_path* imports."""
        imports = self._imports.get(file_path, [])
        if not imports:
            return ""
        lines = ["### Imports"]
        for module_name, names in imports[:10]:
            if names:
                lines.append(f"- from {module_name} import {', '.join(names[:5])}")
        return "\n".join(lines)

    def missing_file_references(self, workspace: str | Path) -> list[str]:
        """Return CMake-referenced source/test/header files that do not exist."""
        ws = Path(workspace)
        missing = {
            ref for ref in self._cmake_refs
            if not ref.startswith("/") and not (ws / ref).exists()
        }
        return sorted(missing)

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

            rel_path = py_file.relative_to(workspace).as_posix()
            module = _infer_module(rel_path)
            self._extract_python_symbols(tree, rel_path, module)

    def _extract_python_symbols(
        self, tree: ast.AST, rel_path: str, module: str
    ) -> None:
        # Track imports for this file
        file_imports: list[tuple[str, list[str]]] = []

        for node in ast.walk(tree):
            # Import tracking
            if isinstance(node, ast.Import):
                for alias in node.names:
                    file_imports.append((alias.name, [alias.asname or alias.name]))
            elif isinstance(node, ast.ImportFrom):
                module_name = node.module or ""
                names = [alias.asname or alias.name for alias in node.names]
                file_imports.append((module_name, names))

            elif isinstance(node, ast.ClassDef):
                sym = _class_symbol(node, rel_path, module)
                self._add(sym)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_"):
                    continue
                sym = _function_symbol(node, rel_path, module)
                self._add(sym)
                # Route decorators
                for method, path in _extract_routes(node):
                    self._add(SymbolInfo(
                        name=f"{method} {path}",
                        kind="route",
                        file=rel_path,
                        line=node.lineno,
                        signature=f"{method} {path}",
                        module=module,
                    ))
                # Call graph: extract function calls from body
                callees = _extract_callees(node)
                if callees:
                    self._call_graph.setdefault(node.name, []).extend(
                        c for c in callees if c not in self._call_graph.get(node.name, [])
                    )

        if file_imports:
            self._imports[rel_path] = file_imports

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

            rel_path = ts_file.relative_to(workspace).as_posix()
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

    # ── C/C++ and CMake Scanning ────────────────────────────────

    def _scan_cpp(self, root: Path, workspace: Path) -> None:
        for cpp_file in sorted(root.rglob("*")):
            if cpp_file.suffix not in _CPP_EXTS:
                continue
            if any(p.startswith(".") for p in cpp_file.parts):
                continue
            try:
                source = cpp_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            rel_path = cpp_file.relative_to(workspace).as_posix()
            module = _infer_module(rel_path)
            self._extract_cpp_symbols(source, rel_path, module)

    def _extract_cpp_symbols(self, source: str, rel_path: str, module: str) -> None:
        for line_no, line in enumerate(source.splitlines(), start=1):
            include = re.match(r"\s*#\s*include\s*[<\"]([^>\"]+)[>\"]", line)
            if include:
                header = include.group(1)
                self._add(SymbolInfo(
                    name=header,
                    kind="include",
                    file=rel_path,
                    line=line_no,
                    signature=f"#include {header}",
                    module=module,
                ))

            class_match = re.match(r"\s*(class|struct)\s+([A-Za-z_]\w*)\b", line)
            if class_match:
                kind, name = class_match.groups()
                self._add(SymbolInfo(
                    name=name,
                    kind=kind,
                    file=rel_path,
                    line=line_no,
                    signature=f"{kind} {name}",
                    module=module,
                ))

            enum_match = re.match(r"\s*enum\s+(?:class\s+)?([A-Za-z_]\w*)\b", line)
            if enum_match:
                name = enum_match.group(1)
                self._add(SymbolInfo(
                    name=name,
                    kind="enum",
                    file=rel_path,
                    line=line_no,
                    signature=f"enum {name}",
                    module=module,
                ))

            function_match = _CPP_FUNCTION_RE.match(line)
            if function_match:
                name = function_match.group("name")
                if name not in _CPP_CONTROL_WORDS:
                    self._add(SymbolInfo(
                        name=name,
                        kind="function",
                        file=rel_path,
                        line=line_no,
                        signature=line.strip().rstrip("{").rstrip(";").strip(),
                        module=module,
                    ))

    def _scan_cmake(self, workspace: Path) -> None:
        cmake_files = [workspace / "CMakeLists.txt"]
        cmake_files.extend(sorted(workspace.rglob("*.cmake")))
        seen: set[str] = set()
        for cmake_file in cmake_files:
            if not cmake_file.exists():
                continue
            rel_parts = cmake_file.relative_to(workspace).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            if any(part in {"build", "CMakeFiles", "_deps"} for part in rel_parts):
                continue
            try:
                source = cmake_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            rel_path = cmake_file.relative_to(workspace).as_posix()
            for match in _CMAKE_REF_RE.finditer(source):
                ref = match.group("path").strip()
                if ref in seen:
                    continue
                seen.add(ref)
                self._cmake_refs.append(ref)
                self._add(SymbolInfo(
                    name=ref,
                    kind="cmake_ref",
                    file=rel_path,
                    line=source[:match.start()].count("\n") + 1,
                    signature=f"CMake references {ref}",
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
        own_parts = PurePosixPath(own[0].file).parts
        try:
            idx = own_parts.index(module)
            parent = PurePosixPath(*own_parts[:idx]).as_posix()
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
    app/user/models.py          →  user
    include/platform_io/io.h    →  platform_io
    """
    parts = Path(rel_path).parts
    try:
        app_idx = parts.index("app")
        if app_idx + 1 < len(parts):
            return parts[app_idx + 1]
    except ValueError:
        pass
    if len(parts) > 1 and parts[0] == "include":
        return parts[1]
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
        "struct": "S", "enum": "E", "include": "INC", "cmake_ref": "CM",
    }.get(kind, "?")


def _extract_callees(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Extract function names called within a function body."""
    callees: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Name):
                callees.append(child.func.id)
            elif isinstance(child.func, ast.Attribute):
                callees.append(child.func.attr)
    return callees


def _extract_terms(text: str) -> list[str]:
    """Extract meaningful search terms from requirement/design text.

    Returns lowercase distinct terms, filtering out common stopwords.
    """
    import re as _re
    _STOP = {
        "the", "a", "an", "is", "are", "be", "to", "of", "in", "for",
        "on", "with", "and", "or", "not", "this", "that", "it", "by",
        "as", "at", "from", "all", "each", "can", "has", "have", "will",
        "should", "must", "shall", "may", "use", "using", "used", "test",
        "when", "where", "which", "who", "how", "what", "no", "if", "else",
        "return", "feature", "functional", "requirements", "design",
        "architecture", "data", "model", "flow", "api", "endpoint",
        "1", "2", "3", "4", "5", "0",
    }
    words = _re.findall(r"[A-Za-z][a-z]+|[A-Z]{2,}", text)
    terms: list[str] = []
    seen: set[str] = set()
    for w in words:
        wl = w.lower()
        if wl not in _STOP and len(wl) >= 2 and wl not in seen:
            seen.add(wl)
            terms.append(wl)
    return terms


def _relevance_score(sym: SymbolInfo, terms: list[str]) -> int:
    """Score a symbol against query terms. Higher = more relevant."""
    score = 0
    name_lower = sym.name.lower()
    sig_lower = sym.signature.lower()

    for term in terms:
        # Exact name match
        if term == name_lower:
            score += 10
        # Partial name match
        elif term in name_lower:
            score += 5
        # Term appears in signature
        elif term in sig_lower:
            score += 2
        # Module name matches
        elif sym.module and term in sym.module.lower():
            score += 3

    # Boost: routes are high-value for API tasks
    if sym.kind == "route":
        score += 2
    # Boost: classes are more important than standalone functions
    if sym.kind == "class":
        score += 1

    return score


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
        connector = "`-- " if is_last else "|-- "
        if entry.is_dir():
            lines.append(f"{prefix}{connector}{entry.name}/")
            extension = "    " if is_last else "|   "
            _render_tree(entry, root, lines, prefix + extension, max_depth - 1)
        elif entry.suffix in (".py", ".ts", ".tsx", ".js", ".css", *_CPP_EXTS):
            lines.append(f"{prefix}{connector}{entry.name}")


def _render_selected_tree(
    entries: list[Path], root: Path, lines: list[str], max_depth: int,
) -> None:
    """Render selected top-level project entries."""
    for i, entry in enumerate(entries):
        is_last = i == len(entries) - 1
        connector = "`-- " if is_last else "|-- "
        if entry.is_dir():
            lines.append(f"{connector}{entry.name}/")
            extension = "    " if is_last else "|   "
            _render_tree(entry, root, lines, prefix=extension, max_depth=max_depth)
        else:
            lines.append(f"{connector}{entry.name}")
