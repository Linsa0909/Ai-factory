# Provider Notes

This skill is portable because the runtime and the host agent communicate through a simple request/response contract.

## Codex

Codex can load `SKILL.md` directly. Use the bundled references only as needed.

## Claude Code

Claude Code can read `AGENTS.md` as the main entry. If it does not auto-load zip skills, extract the zip and point Claude Code at this folder.

## Reasonix

Reasonix or similar agent hosts should load `AGENTS.md`, then read `references/agent-contract.md` and `references/patch-format.md`. Route model work to the current agent and run local helper scripts for verification.

## Generic Agent

For any other agent:

1. Extract the zip.
2. Read `AGENTS.md`.
3. Read references required by the user task.
4. Use `assets/runtime` as bundled Python source if no installed `ai_runtime` is available.
5. Return complete file code blocks for code-producing work.

## Important Limitation

The bundled Python runtime cannot call the current host model by itself. The host must either:

- execute the agent task interactively and return the output; or
- provide an adapter that maps the request fields to the host model API and wraps the response as an AgentResult.
