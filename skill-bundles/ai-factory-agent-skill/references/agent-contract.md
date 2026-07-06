# Host Agent Contract

Use this contract when adapting Ai-factory to Codex, Claude Code, Reasonix, or another agent host.

## Request Fields

An agent task request has these fields:

```text
task_type
prompt
context
workspace
role
expected_output
metadata
```

Important metadata keys:

- `task_id`: Stable DAG task id.
- `module`: Feature/module name.
- `allowed_patterns`: File path patterns the task may change.
- `code_producing`: Whether output must include file patches.
- `attempt`: 1-based attempt number.
- `retry_count`: Previous retries.

## Response Fields

Return:

```text
success: true or false
output: markdown text or complete file code blocks
files_changed: []
tokens_used: 0 if unavailable
model: host agent name
```

For host adapters, leave `files_changed` empty. The runtime fills it after applying patches.

## Expected Output

- `markdown`: Return analysis or review markdown.
- `file-patch`: Return one or more complete file code blocks with paths.

## Failure Rules

Return `success=false` when:

- the request cannot be completed with the provided context;
- code-producing output would require changing files outside `allowed_patterns`;
- local verification or repository constraints show the requested change is unsafe.

Do not claim success just because the answer sounds plausible. Verification is local.
