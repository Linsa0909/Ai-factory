# Ai-factory Agent Instructions

This zip is a portable agent skill. It can be loaded by Codex as a skill through `SKILL.md`, or by other coding agents by reading this file.

## Role

Use Ai-factory as an engineering harness for feature work. Do not skip straight to implementation when the request needs a staged workflow.

## Workflow

1. Clarify or extract the feature requirement.
2. Produce structured requirements.
3. Produce architecture/design.
4. Read the real repository before generating tests or code.
5. Generate tests first when feasible.
6. Implement with complete file patches.
7. Run local verification.
8. If verification fails, fix only the failing behavior within scope.
9. Stop when verification passes or convergence rules require human input.

## Required References

- Read `COMMANDS.md` when a user sends `/ai-factory <command>`.
- Read `references/runtime-workflow.md` for task order.
- Read `references/agent-contract.md` for host-agent request/response rules.
- Read `references/patch-format.md` for file patch format.
- Read `references/provider-notes.md` when adapting this skill to Codex, Claude Code, Reasonix, or another host.

## Local Runtime

The runtime is bundled in `assets/runtime`. Helper scripts already add it to Python import paths.

Use:

```bash
python scripts/run_verification.py --workspace /path/to/project
```

For host-agent work, generate the requested output yourself and return it as markdown or complete file code blocks. The runtime or embedding layer will parse and apply patches.
