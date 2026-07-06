from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _add_bundled_runtime() -> None:
    skill_root = Path(__file__).resolve().parents[1]
    runtime_root = skill_root / "assets" / "runtime"
    if runtime_root.exists():
        sys.path.insert(0, str(runtime_root))


def main() -> int:
    parser = argparse.ArgumentParser(description="Print Ai-factory repository index summary.")
    parser.add_argument("--workspace", required=True, help="Target project workspace")
    parser.add_argument("--module", default="", help="Optional module name")
    args = parser.parse_args()

    _add_bundled_runtime()
    from ai_runtime.repository_index import RepositoryIndex

    index = RepositoryIndex()
    index.scan(args.workspace)
    print(f"symbols={len(index)}")
    if args.module:
        print(index.summary_for_module(args.module))
    else:
        for symbol in index.all_symbols()[:100]:
            print(symbol.to_summary_line())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
