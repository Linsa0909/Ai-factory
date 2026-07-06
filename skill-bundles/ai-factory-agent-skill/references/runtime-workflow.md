# Runtime Workflow

Ai-factory turns feature work into a DAG. Use this order unless the user asks for a narrower task.

## Backend Chain

```text
requirement -> design -> read-code -> testgen -> dev -> verify -> review
```

## Frontend Chain

```text
design -> ui-design -> component-test -> page-dev -> e2e-test -> verify
```

## Task Responsibilities

- `requirement`: Convert user intent into structured requirements, API notes, data model, edge cases, and test focus.
- `design`: Produce architecture, module breakdown, directory expectations, data flow, and error handling.
- `read-code`: Inspect the actual repository before test or code generation. Report structure, entrypoints, symbols, mismatches, missing files, placeholder tests, and verification risks.
- `testgen`: Generate real tests as complete file patches.
- `dev`: Implement the feature. Do not modify generated tests unless the user explicitly asks.
- `verify`: Run local tools. This is not a model task.
- `review`: Report quality issues after verification.

## Harness Responsibilities

The runtime owns:

- task graph persistence under `.ai-factory/state/task_graph.json`;
- context artifacts under `.ai-factory/artifacts/context`;
- repository indexing for Python, TypeScript, C/C++, and CMake;
- patch extraction from fenced code blocks;
- scope validation;
- local verification;
- fix-loop retry/convergence control.

The host agent owns:

- generating markdown analysis;
- generating complete file code blocks;
- deciding how to answer host prompts using the provided context.
