from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path


def _add_bundled_runtime() -> None:
    skill_root = Path(__file__).resolve().parents[1]
    runtime_root = skill_root / "assets" / "runtime"
    if runtime_root.exists():
        sys.path.insert(0, str(runtime_root))


async def _run(workspace: str) -> int:
    _add_bundled_runtime()
    from ai_runtime.executor import ExecutionRunner

    result = await ExecutionRunner(workspace).run_verification()
    print(f"success={result.success}")
    print(f"command={result.command}")
    if result.stdout:
        print("\n[stdout]")
        print(result.stdout)
    if result.stderr:
        print("\n[stderr]")
        print(result.stderr)
    return 0 if result.success else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Ai-factory local verification.")
    parser.add_argument("--workspace", required=True, help="Target project workspace")
    args = parser.parse_args()
    return asyncio.run(_run(args.workspace))


if __name__ == "__main__":
    raise SystemExit(main())
