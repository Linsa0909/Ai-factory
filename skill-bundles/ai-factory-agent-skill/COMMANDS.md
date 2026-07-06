# /ai-factory Commands

This file defines the host-facing slash command surface for the Ai-factory portable skill.

Agents should treat every user request shaped like:

```text
/ai-factory <command> [arguments]
```

as an instruction to use this skill. If the host has a real slash-command router, map these commands to the same behavior. If the host only passes text to the agent, the agent should interpret the command using this document.

## Command Summary

| Command | Purpose |
| --- | --- |
| `/ai-factory help` | Show supported commands and usage. |
| `/ai-factory init <module> "<requirement>"` | Create the feature workflow and store the submitted requirement. |
| `/ai-factory requirement <module>` | Convert submitted requirement into structured requirements. |
| `/ai-factory design <module>` | Produce architecture and implementation design. |
| `/ai-factory read-code <module>` | Inspect existing repository code before tests or implementation. |
| `/ai-factory testgen <module>` | Generate tests first and write them as file patches. |
| `/ai-factory dev <module>` | Implement code using requirements, design, read-code, and test artifacts. |
| `/ai-factory verify` | Run local verification. |
| `/ai-factory fix <module>` | Fix local verification failures within scope. |
| `/ai-factory review <module>` | Review verified changes. |
| `/ai-factory status` | Show task graph status. |
| `/ai-factory run <module>` | Continue the workflow until done, blocked, or timeout. |

## What `module` Means

`module` is the feature namespace for one unit of work. It is not limited to a Python module.

Use it as:

- the feature name: `user`, `auth`, `payment`, `platform-io`;
- the artifact namespace under `.ai-factory/artifacts/context/<module>/`;
- the task id suffix, such as `REQ-USER` or `DEV-PAYMENT`;
- the default scope hint for files the runtime may change.

Pick a short name that matches the target repository when possible. If the project already has `backend/app/user`, use `user`. If the feature is a C++ platform I/O layer, use `platform-io`.

## Common Flow

Use this when starting a new feature:

```text
/ai-factory init user "Implement user create, read, and list APIs with tests"
/ai-factory run user
```

Use this when you want human checkpoints between stages:

```text
/ai-factory init user "Implement user create, read, and list APIs with tests"
/ai-factory requirement user
/ai-factory design user
/ai-factory read-code user
/ai-factory testgen user
/ai-factory dev user
/ai-factory verify
/ai-factory review user
```

## /ai-factory help

Usage:

```text
/ai-factory help
```

Process:

- Read this `COMMANDS.md`.
- Summarize available commands.
- Do not modify files.

Output:

- A short command list.
- Suggested next command based on the current request.

## /ai-factory init

Usage:

```text
/ai-factory init <module> "<requirement>"
```

Example:

```text
/ai-factory init payment "Add payment refund API with tests"
```

Process:

- Create or load Ai-factory runtime for the current workspace.
- Submit the feature/module and requirement text.
- Let capability analysis decide backend, frontend, or fullstack workflow.
- Persist the initial task graph.

Artifacts:

- `.ai-factory/state/task_graph.json`
- `.ai-factory/artifacts/context/<module>/submitted-requirement.md`

Use when:

- Starting a new feature.
- Creating a resumable task graph before running any agent stage.

Notes:

- `init` builds the workflow. It does not need to complete every task.
- Run `/ai-factory status` after init to see the graph.

## /ai-factory requirement

Usage:

```text
/ai-factory requirement <module>
```

Process:

- Read the submitted requirement and any existing requirement docs.
- Produce structured requirements: feature, functional requirements, API design, data model, edge cases, and test focus.
- Store the output as a context artifact.

Artifacts:

- `.ai-factory/artifacts/context/<module>/requirement.md`
- Updated `.ai-factory/state/task_graph.json`

Use when:

- The original request is vague or needs a stable product/spec layer.

## /ai-factory design

Usage:

```text
/ai-factory design <module>
```

Process:

- Read requirement artifacts.
- Produce architecture, module breakdown, directory structure, data flow, DB schema if relevant, and error handling.
- Store the design for downstream read-code, testgen, dev, and review tasks.

Artifacts:

- `.ai-factory/artifacts/context/<module>/design.md`
- Updated task graph state.

Use when:

- Implementation needs an architecture checkpoint before tests or code.

## /ai-factory read-code

Usage:

```text
/ai-factory read-code <module>
```

Process:

- Scan the existing repository.
- Inspect real files before generating tests or code.
- Report project structure, build entrypoints, test entrypoints, core symbols, doc/code mismatches, missing generated files, placeholder tests, and verification risks.
- For C/C++ projects, inspect CMake references and header/source linkage risk.

Artifacts:

- `.ai-factory/artifacts/context/<module>/read-code.md`
- Repository index context used by later tasks.

Use when:

- Before `testgen` or `dev`.
- When the agent must not guess paths, symbols, or build commands.

Can it read existing files?

- Yes. This is the main command for reading existing files before development.
- It should use real repository files and the bundled `RepositoryIndex`, not only user descriptions.

## /ai-factory testgen

Usage:

```text
/ai-factory testgen <module>
```

Process:

- Read requirement, design, read-code report, and repository context.
- Generate test files as complete file code blocks with paths.
- Apply test file patches after scope validation.
- Re-read generated test files into `TestArtifact`.

Artifacts:

- Test files, such as `tests/test_<feature>.py`, `tests/test_<feature>.cpp`, or frontend test files.
- Test metadata extracted from disk: test file paths, test function names, API contracts, and test file snippets.
- Updated task graph state.

Use when:

- You want tests to constrain implementation before code generation.

Test validity:

- A test is not considered real just because the agent describes it.
- It must be written to disk as a supported file patch.
- It must be discoverable by the project test runner.
- It must participate in local verification.

## /ai-factory dev

Usage:

```text
/ai-factory dev <module>
```

Process:

- Read requirement, design, read-code, generated test artifacts, and repository index.
- Generate implementation files as complete file code blocks with paths.
- Validate changed files against allowed scope.
- Apply patches atomically.
- Rescan the repository index after success.

Artifacts:

- Source files changed by the implementation.
- Updated task graph state.
- Updated repository index for downstream tasks.

Use when:

- Tests and code context are ready.

Important:

- Do not modify generated tests unless the user explicitly asks.
- Prefer existing local patterns and symbols discovered by `read-code`.

## /ai-factory verify

Usage:

```text
/ai-factory verify
```

Process:

- Run local verification using `ExecutionRunner`.
- For Python projects, run pytest, ruff, and mypy.
- For CMake/C++ projects, run static C++ checks, configure/build, and ctest.
- Return local command output as the source of truth.

Artifacts:

- Verification output stored in task state when run as part of the workflow.
- No source files should be modified by verify itself.

Use when:

- After `dev`.
- Whenever you need a local truth check.

How code is judged:

- Passing local verification is the primary success signal.
- Model self-assessment is not enough.
- If verification fails, the workflow should move to `fix` or human review.

## /ai-factory fix

Usage:

```text
/ai-factory fix <module>
```

Process:

- Read the latest verification failure.
- Ask the host agent for a minimal fix.
- Apply only complete file patches within scope.
- Re-run verification.
- Stop after max retries, repeated same error, non-shrinking output, scope violation, or missing patches.

Artifacts:

- Source files changed by the fix.
- Retry state in `.ai-factory/state/task_graph.json`.
- Failure/convergence reason if human input is required.

Use when:

- Verification failed and the fix appears local to the feature scope.

Important:

- Fix only failing behavior.
- Do not expand requirements during fix.

## /ai-factory review

Usage:

```text
/ai-factory review <module>
```

Process:

- Read requirements, design, read-code, implementation output, and verification result.
- Produce a review focused on correctness, safety, edge cases, missing tests, and maintainability.

Artifacts:

- Review markdown in task outputs.
- Updated task graph state.

Use when:

- Local verification has passed.
- You want a final quality gate before commit or PR.

## /ai-factory status

Usage:

```text
/ai-factory status
```

Process:

- Read `.ai-factory/state/task_graph.json`.
- Count task statuses.
- Show backend/frontend progress when available.

Output:

- Total task count.
- Counts by status.
- Current plan type if available.
- Backend/frontend passed counts if available.

Use when:

- Resuming work.
- Checking whether the workflow is blocked, done, or still running.

## /ai-factory run

Usage:

```text
/ai-factory run <module>
```

Process:

- Load the existing task graph for the module.
- Run ready tasks in dependency order.
- Continue until done, blocked, or timeout.
- Use local verification for verify tasks.
- Enter fix loop on verify failures when configured.

Artifacts:

- All artifacts produced by the executed stages.
- Updated task graph state.
- Source/test/docs patches generated by code-producing stages.

Use when:

- After `init`.
- When you want Ai-factory to drive the full workflow.

## Test-First Policy

The standard workflow is test-first for implementation:

```text
requirement -> design -> read-code -> testgen -> dev -> verify
```

This means code generation should normally happen after tests are generated. Hosts should enforce this for `/ai-factory dev <module>` by checking whether relevant test artifacts exist. If tests do not exist and the user did not explicitly skip tests, run `/ai-factory testgen <module>` first.

Allowed exceptions:

- The user explicitly asks to skip tests.
- The task is documentation-only.
- The change is exploratory and the user asks for a draft.
- The repository has no runnable test setup yet; in that case, `read-code` should report this risk.

## Patch Rules

Code-producing commands must return complete file patches:

```python:backend/app/user/service.py
def get_user():
    return {"id": 1}
```

Do not return unified diffs for runtime-applied changes.

Never write these paths through generated patches:

```text
.git/*
.ai-factory/*
profiles/*
build/*
.codegraph/*
```

## Current Portable Zip Behavior

This zip provides the command specification and helper scripts. Some hosts may support real slash-command routing. Other hosts will pass `/ai-factory <command>` as plain text; in that case, the agent must interpret this document and execute the matching behavior.

Currently bundled helper scripts:

```text
python scripts/inspect_workspace.py --workspace <project> [--module <module>]
python scripts/run_verification.py --workspace <project>
```

These cover repository inspection and local verification. Full host-agent orchestration requires the host to route model tasks through the contract in `references/agent-contract.md`.
