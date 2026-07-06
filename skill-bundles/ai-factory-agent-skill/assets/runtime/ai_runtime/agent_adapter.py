"""Provider-neutral adapter for host, Claude CLI, and DeepSeek agent calls."""

from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ai_runtime.policy import ROUTING

COMPLEX_DEEPSEEK_MODEL = "deepseek-v4-pro"
COMPLEX_DEEPSEEK_MIN_TOKENS = 131072
COMPLEX_DEEPSEEK_CONTEXT_CHARS = 12000
HOST_TASKS = {
    "requirement",
    "design",
    "read-code",
    "testgen",
    "dev",
    "docs",
    "review",
    "ui-design",
    "component-test",
    "page-dev",
    "e2e-test",
}


@dataclass
class AgentResult:
    """Result from an agent invocation."""
    success: bool
    output: str
    files_changed: list[str]  # Populated by PatchEngine after code extraction. Always empty here.
    tokens_used: int
    model: str


@dataclass(frozen=True)
class AgentRequest:
    """Provider-neutral request passed to an agent implementation."""

    task_type: str
    prompt: str
    context: str
    workspace: str
    role: str = ""
    expected_output: str = ""
    metadata: dict[str, object] = field(default_factory=dict)


class AgentProvider(Protocol):
    """Minimal interface for pluggable agent providers."""

    async def run(self, request: AgentRequest) -> AgentResult:
        """Execute an agent request and return normalized output."""


HostAgentHandler = Callable[[AgentRequest], AgentResult | Awaitable[AgentResult]]


class HostAgentProvider:
    """Delegate agent work to the embedding host, such as Codex or Reasonix.

    The Python runtime cannot call the current host model by itself. A skill or
    embedding layer injects a handler that turns AgentRequest into AgentResult.
    """

    def __init__(self, handler: HostAgentHandler | None = None) -> None:
        self.handler = handler

    async def run(self, request: AgentRequest) -> AgentResult:
        if self.handler is None:
            return AgentResult(
                success=False,
                output=(
                    "HostAgentProvider requires an injected handler from the "
                    "embedding agent runtime."
                ),
                files_changed=[],
                tokens_used=0,
                model="host",
            )

        try:
            result = self.handler(request)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            return AgentResult(
                success=False,
                output=f"Host agent handler failed: {exc}",
                files_changed=[],
                tokens_used=0,
                model="host",
            )

        if not isinstance(result, AgentResult):
            return AgentResult(
                success=False,
                output=(
                    "Host agent handler returned invalid result: "
                    f"{type(result).__name__}"
                ),
                files_changed=[],
                tokens_used=0,
                model="host",
            )
        return result


@dataclass
class DeepSeekSettings:
    model: str = "deepseek-v4-flash"
    temperature: float = 0.2
    max_tokens: int = 65536


class AgentAdapter:
    """Route task requests to host, Claude CLI, DeepSeek, or custom providers."""

    def __init__(
        self,
        deepseek_api_key: str = "",
        deepseek_base_url: str = "",
        deepseek_model: str = "",
        deepseek_temperature: float | None = None,
        deepseek_max_tokens: int | None = None,
        routing: Mapping[str, str] | None = None,
        default_provider: str = "deepseek",
        host_handler: HostAgentHandler | None = None,
        providers: Mapping[str, AgentProvider] | None = None,
    ) -> None:
        self._routing = dict(routing or ROUTING)
        self._default_provider = default_provider
        self.providers = dict(providers or {})
        self.providers.setdefault("host", HostAgentProvider(host_handler))
        self.deepseek_api_key = deepseek_api_key or os.getenv("DEEPSEEK_API_KEY", "")
        self.deepseek_base_url = deepseek_base_url or os.getenv(
            "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
        )
        model_from_env = os.getenv("AGENTDEVOS_DEEPSEEK_MODEL", "")
        self._deepseek_model_explicit = bool(deepseek_model or model_from_env)
        self.deepseek_settings = DeepSeekSettings(
            model=deepseek_model or model_from_env or "deepseek-v4-flash",
            temperature=(
                deepseek_temperature
                if deepseek_temperature is not None
                else float(os.getenv("AGENTDEVOS_DEEPSEEK_TEMPERATURE", "0.2"))
            ),
            max_tokens=(
                deepseek_max_tokens
                if deepseek_max_tokens is not None
                else int(os.getenv("AGENTDEVOS_DEEPSEEK_MAX_TOKENS", "65536"))
            ),
        )

    @classmethod
    def host_mode(
        cls,
        host_handler: HostAgentHandler | None = None,
        deepseek_api_key: str = "",
        deepseek_base_url: str = "",
        deepseek_model: str = "",
        deepseek_temperature: float | None = None,
        deepseek_max_tokens: int | None = None,
        providers: Mapping[str, AgentProvider] | None = None,
    ) -> "AgentAdapter":
        """Create an adapter that routes agent tasks to the embedding host."""
        routing = {task_type: "host" for task_type in HOST_TASKS}
        return cls(
            deepseek_api_key=deepseek_api_key,
            deepseek_base_url=deepseek_base_url,
            deepseek_model=deepseek_model,
            deepseek_temperature=deepseek_temperature,
            deepseek_max_tokens=deepseek_max_tokens,
            routing=routing,
            default_provider="host",
            host_handler=host_handler,
            providers=providers,
        )

    def route(self, task_type: str) -> str:
        """Return the provider name for a given task type."""
        return self._routing.get(task_type, self._default_provider)

    async def run(
        self,
        task_type: str,
        prompt: str,
        context: str,
        workspace: str,
        metadata: Mapping[str, object] | None = None,
        expected_output: str = "",
    ) -> AgentResult:
        """Dispatch to the configured provider and return a normalized result."""
        provider_name = self.route(task_type)
        if provider_name == "claude":
            return await self._run_claude(prompt, context, workspace)
        if provider_name == "deepseek":
            return await self._run_deepseek(prompt, context, workspace, task_type=task_type)

        provider = self.providers.get(provider_name)
        if provider is None:
            return AgentResult(
                success=False,
                output=f"Agent provider not configured: {provider_name}",
                files_changed=[],
                tokens_used=0,
                model=provider_name,
            )

        return await provider.run(AgentRequest(
            task_type=task_type,
            prompt=prompt,
            context=context,
            workspace=workspace,
            role=provider_name,
            expected_output=expected_output,
            metadata=dict(metadata or {}),
        ))

    def resolve_deepseek_settings(self, task_type: str, context: str) -> DeepSeekSettings:
        """Pick DeepSeek settings for this request without overriding explicit model config."""
        if self._deepseek_model_explicit or not self._is_complex_codegen(task_type, context):
            return self.deepseek_settings

        return DeepSeekSettings(
            model=COMPLEX_DEEPSEEK_MODEL,
            temperature=self.deepseek_settings.temperature,
            max_tokens=max(self.deepseek_settings.max_tokens, COMPLEX_DEEPSEEK_MIN_TOKENS),
        )

    def _is_complex_codegen(self, task_type: str, context: str) -> bool:
        """Heuristic router: cheap and deterministic, so model choice is auditable."""
        if task_type not in {"dev", "testgen", "component-test", "page-dev", "e2e-test"}:
            return False

        context_lower = context.lower()
        if len(context_lower) >= COMPLEX_DEEPSEEK_CONTEXT_CHARS:
            return True

        strong_markers = (
            "cmakelists.txt",
            ".cpp",
            ".cc",
            ".cxx",
            ".hpp",
            ".hh",
            ".hxx",
            "linkage",
            "undefined reference",
            "concurrency",
            "thread",
            "security",
            "auth",
            "migration",
            "multi-module",
            "multiple modules",
        )
        if any(marker in context_lower for marker in strong_markers):
            return True

        path_markers = (
            "\nsrc/",
            "\ninclude/",
            "\nbackend/",
            "\nfrontend/src/",
            " src/",
            " include/",
            " backend/",
            " frontend/src/",
        )
        return sum(1 for marker in path_markers if marker in context_lower) >= 3

    async def _run_claude(self, prompt: str, context: str, workspace: str) -> AgentResult:
        """Call Claude via CLI subprocess. Writes prompt to temp file, executes claude CLI."""
        full_prompt = f"{prompt}\n\n## Context\n\n{context}"
        prompt_dir = Path(workspace) / ".ai-factory" / "artifacts" / "prompts"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        prompt_file = prompt_dir / f"claude-{ts}.md"
        prompt_file.write_text(full_prompt)

        try:
            proc = await asyncio.create_subprocess_exec(
                "claude", "--print", "--output-format", "text",
                "--permission-mode", "plan", str(prompt_file),
                cwd=workspace,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return AgentResult(
                success=False, output="Claude CLI not found on PATH",
                files_changed=[], tokens_used=0, model="claude",
            )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
        except asyncio.TimeoutError:
            proc.kill()
            return AgentResult(
                success=False, output="Claude CLI timeout",
                files_changed=[], tokens_used=0, model="claude",
            )
        return AgentResult(
            success=proc.returncode == 0,
            output=stdout.decode() if stdout else "",
            files_changed=[], tokens_used=0, model="claude",
        )

    async def _run_deepseek(
        self,
        prompt: str,
        context: str,
        workspace: str,
        task_type: str = "",
    ) -> AgentResult:
        """Call DeepSeek API via HTTP."""
        if not self.deepseek_api_key:
            return AgentResult(
                success=False, output="DeepSeek API key not configured",
                files_changed=[], tokens_used=0, model="deepseek",
            )
        try:
            import httpx
        except ImportError:
            return AgentResult(
                success=False, output="httpx not installed",
                files_changed=[], tokens_used=0, model="deepseek",
            )
        settings = self.resolve_deepseek_settings(task_type, context)
        try:
            async with httpx.AsyncClient(timeout=300) as client:
                resp = await client.post(
                    f"{self.deepseek_base_url}/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.deepseek_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": settings.model,
                        "messages": [
                            {"role": "system", "content": prompt},
                            {"role": "user", "content": context},
                        ],
                        "temperature": settings.temperature,
                        "max_tokens": settings.max_tokens,
                    },
                )
                if resp.status_code != 200:
                    return AgentResult(
                        success=False, output=resp.text,
                        files_changed=[], tokens_used=0, model="deepseek",
                    )
                data = resp.json()
                usage = data.get("usage", {})
                return AgentResult(
                    success=True,
                    output=data["choices"][0]["message"]["content"],
                    files_changed=[],
                    tokens_used=usage.get("total_tokens", 0),
                    model="deepseek",
                )
        except (
            httpx.ConnectError,
            httpx.TimeoutException,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            KeyError,
            IndexError,
            json.JSONDecodeError,
        ) as exc:
            return AgentResult(
                success=False, output=str(exc),
                files_changed=[], tokens_used=0, model="deepseek",
            )
