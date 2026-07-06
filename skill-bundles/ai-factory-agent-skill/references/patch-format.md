# Patch Format

Ai-factory applies files from fenced code blocks. Always return complete file contents, not diffs.

## Preferred Format

````markdown
```python:backend/app/user/service.py
def get_user():
    return {"id": 1}
```
```tsx:frontend/src/pages/Home.tsx
export function Home() {
  return null
}
```
```cpp:src/io.cpp
int answer() { return 42; }
```
```cmake:CMakeLists.txt
add_library(app src/io.cpp)
```
```markdown:README.md
# Project
```
````

## Supported File Types

Common source, config, and docs files are supported:

```text
.py .ts .tsx .js .jsx .css .md .json .yaml .yml
.h .hpp .hh .hxx .cpp .cc .cxx .c .cmake
CMakeLists.txt
```

## Scope Rules

Respect the task metadata `allowed_patterns`. Never write:

```text
.git/*
.ai-factory/*
profiles/*
build/*
.codegraph/*
```

For `dev`, prefer module-local implementation files. For `testgen`, prefer test files. For docs tasks, prefer markdown docs.

## Non-Code Tasks

For `requirement`, `design`, `read-code`, and `review`, return markdown only. Do not emit file patches unless the user explicitly asks.
