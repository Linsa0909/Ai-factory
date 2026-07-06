---
name: ai-factory-agent-skill
description: Agent-neutral development pipeline skill for using Ai-factory runtime across Codex, Claude Code, Reasonix, and other coding agents. Use when an agent should turn a feature request into a staged workflow with requirements, design, code reading, test generation, implementation, local verification, patch application, and fix-loop recovery, or when packaging/running the Ai-factory runtime from a portable skill zip.
---

# Ai-factory Agent Skill

Use this skill to run an engineering workflow around a target repository instead of doing one-shot code generation.

## First Steps

1. Read `COMMANDS.md` when the user invokes `/ai-factory <command>`.
2. Read `AGENTS.md` if the host agent supports generic agent instruction files.
3. Read `references/runtime-workflow.md` for the task DAG and execution order.
4. Read `references/agent-contract.md` before delegating any task to the current host agent.
5. Read `references/patch-format.md` before generating code or tests.
6. Use `scripts/run_verification.py --workspace <project>` for local verification when Python can run.

## Runtime Location

The portable runtime source is bundled under:

```text
assets/runtime/
```

When running helper scripts, they add this bundled runtime to `sys.path` automatically. If the target environment already has `ai_runtime` installed, prefer the installed version only when the user explicitly asks for it.

## Core Rule

Treat the current host agent as the provider for model work, and treat Ai-factory runtime as the harness:

- the host agent writes markdown or complete file code blocks;
- the runtime owns task state, context assembly, patch parsing, scope checks, verification, and fix-loop convergence;
- local verification output wins over model self-assessment.

## Output Discipline

For code-producing tasks, output complete file contents as fenced code blocks with paths:

```python:backend/app/example/service.py
def example():
    return True
```

Do not use unified diffs for runtime-applied changes.
