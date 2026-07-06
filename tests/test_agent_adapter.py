from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from ai_runtime.agent_adapter import AgentAdapter, AgentRequest, AgentResult, HostAgentProvider


async def test_route_returns_claude_for_design():
    adapter = AgentAdapter()
    assert adapter.route("design") == "claude"
    assert adapter.route("review") == "claude"
    assert adapter.route("requirement") == "claude"
    assert adapter.route("read-code") == "claude"


async def test_route_returns_deepseek_for_codegen():
    adapter = AgentAdapter()
    assert adapter.route("dev") == "deepseek"
    assert adapter.route("testgen") == "deepseek"
    assert adapter.route("docs") == "deepseek"


async def test_route_returns_deepseek_for_unknown():
    adapter = AgentAdapter()
    assert adapter.route("nonexistent") == "deepseek"


async def test_host_provider_uses_injected_handler():
    seen: list[AgentRequest] = []

    async def handler(request: AgentRequest) -> AgentResult:
        seen.append(request)
        return AgentResult(
            success=True,
            output=f"handled {request.task_type}",
            files_changed=[],
            tokens_used=0,
            model="host",
        )

    provider = HostAgentProvider(handler)
    result = await provider.run(AgentRequest(
        task_type="design",
        prompt="prompt",
        context="context",
        workspace="/tmp/project",
    ))

    assert result.success is True
    assert result.output == "handled design"
    assert seen[0].task_type == "design"
    assert seen[0].workspace == "/tmp/project"


async def test_host_provider_without_handler_returns_clear_error():
    provider = HostAgentProvider()

    result = await provider.run(AgentRequest(
        task_type="dev",
        prompt="prompt",
        context="context",
        workspace="/tmp/project",
    ))

    assert result.success is False
    assert result.model == "host"
    assert "requires an injected handler" in result.output


async def test_host_provider_accepts_sync_handler():
    def handler(request: AgentRequest) -> AgentResult:
        return AgentResult(
            success=True,
            output=f"sync {request.task_type}",
            files_changed=[],
            tokens_used=0,
            model="host",
        )

    provider = HostAgentProvider(handler)

    result = await provider.run(AgentRequest(
        task_type="review",
        prompt="prompt",
        context="context",
        workspace="/tmp/project",
    ))

    assert result.success is True
    assert result.output == "sync review"


async def test_host_provider_converts_handler_exception_to_agent_result():
    def handler(request: AgentRequest) -> AgentResult:
        raise RuntimeError("host crashed")

    provider = HostAgentProvider(handler)

    result = await provider.run(AgentRequest(
        task_type="design",
        prompt="prompt",
        context="context",
        workspace="/tmp/project",
    ))

    assert result.success is False
    assert result.model == "host"
    assert "host crashed" in result.output


async def test_host_provider_rejects_non_agent_result_return():
    def handler(request: AgentRequest) -> str:
        return "not an AgentResult"

    provider = HostAgentProvider(handler)  # type: ignore[arg-type]

    result = await provider.run(AgentRequest(
        task_type="design",
        prompt="prompt",
        context="context",
        workspace="/tmp/project",
    ))

    assert result.success is False
    assert result.model == "host"
    assert "invalid result" in result.output


async def test_host_mode_routes_all_agent_tasks_to_host_without_deepseek_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    async def handler(request: AgentRequest) -> AgentResult:
        return AgentResult(
            success=True,
            output=f"host {request.task_type}",
            files_changed=[],
            tokens_used=0,
            model="host",
        )

    adapter = AgentAdapter.host_mode(host_handler=handler)

    assert adapter.route("requirement") == "host"
    assert adapter.route("design") == "host"
    assert adapter.route("read-code") == "host"
    assert adapter.route("testgen") == "host"
    assert adapter.route("dev") == "host"
    assert adapter.route("review") == "host"

    result = await adapter.run("dev", "prompt", "context", "/tmp/project")

    assert result.success is True
    assert result.output == "host dev"


async def test_deepseek_returns_error_without_api_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    adapter = AgentAdapter(deepseek_api_key="")
    result = await adapter._run_deepseek("prompt", "context", "/tmp")
    assert result.success is False
    assert result.model == "deepseek"
    assert "not configured" in result.output


async def test_agent_result_defaults():
    r = AgentResult(success=True, output="hello", files_changed=[], tokens_used=42, model="claude")
    assert r.success is True
    assert r.output == "hello"
    assert r.tokens_used == 42


async def test_deepseek_network_error_returns_agentresult():
    """Verify that a network error (ConnectError) returns success=False AgentResult."""
    adapter = AgentAdapter(deepseek_api_key="test-key")
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.post.side_effect = httpx.ConnectError("connection refused")

    with patch("httpx.AsyncClient") as mock_cls:
        mock_cls.return_value = mock_client
        mock_client.__aenter__.return_value = mock_client
        result = await adapter._run_deepseek("prompt", "context", "/tmp")

    assert result.success is False
    assert result.model == "deepseek"
    assert "connection refused" in result.output


async def test_deepseek_malformed_response_returns_agentresult():
    """Verify that a JSON response missing 'choices' key returns success=False AgentResult."""
    adapter = AgentAdapter(deepseek_api_key="test-key")
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"id": "123"}  # no "choices" key
    mock_client.post.return_value = mock_response

    with patch("httpx.AsyncClient") as mock_cls:
        mock_cls.return_value = mock_client
        mock_client.__aenter__.return_value = mock_client
        result = await adapter._run_deepseek("prompt", "context", "/tmp")

    assert result.success is False
    assert result.model == "deepseek"


async def test_deepseek_model_settings_default_to_v4_flash():
    adapter = AgentAdapter(deepseek_api_key="test-key")

    assert adapter.deepseek_settings.model == "deepseek-v4-flash"
    assert adapter.deepseek_settings.temperature == 0.2
    assert adapter.deepseek_settings.max_tokens == 65536


async def test_deepseek_model_settings_can_be_overridden_by_env(monkeypatch):
    monkeypatch.setenv("AGENTDEVOS_DEEPSEEK_MODEL", "deepseek-v4-pro")
    monkeypatch.setenv("AGENTDEVOS_DEEPSEEK_TEMPERATURE", "0.1")
    monkeypatch.setenv("AGENTDEVOS_DEEPSEEK_MAX_TOKENS", "131072")

    adapter = AgentAdapter(deepseek_api_key="test-key")

    assert adapter.deepseek_settings.model == "deepseek-v4-pro"
    assert adapter.deepseek_settings.temperature == 0.1
    assert adapter.deepseek_settings.max_tokens == 131072


async def test_deepseek_request_uses_configured_model_settings():
    adapter = AgentAdapter(
        deepseek_api_key="test-key",
        deepseek_model="deepseek-v4-pro",
        deepseek_max_tokens=131072,
        deepseek_temperature=0.1,
    )
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"total_tokens": 5},
    }
    mock_client.post.return_value = mock_response

    with patch("httpx.AsyncClient") as mock_cls:
        mock_cls.return_value = mock_client
        mock_client.__aenter__.return_value = mock_client
        result = await adapter._run_deepseek("prompt", "context", "/tmp")

    payload = mock_client.post.call_args.kwargs["json"]
    assert result.success is True
    assert payload["model"] == "deepseek-v4-pro"
    assert payload["temperature"] == 0.1
    assert payload["max_tokens"] == 131072


async def test_deepseek_request_uses_routed_complex_model_settings():
    adapter = AgentAdapter(deepseek_api_key="test-key")
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"total_tokens": 5},
    }
    mock_client.post.return_value = mock_response

    with patch("httpx.AsyncClient") as mock_cls:
        mock_cls.return_value = mock_client
        mock_client.__aenter__.return_value = mock_client
        result = await adapter.run(
            "dev",
            "prompt",
            "CMakeLists.txt\ninclude/app/service.hpp\nsrc/service.cpp\nlinkage risk",
            "/tmp",
        )

    payload = mock_client.post.call_args.kwargs["json"]
    assert result.success is True
    assert payload["model"] == "deepseek-v4-pro"
    assert payload["max_tokens"] == 131072


async def test_deepseek_routes_simple_codegen_to_flash():
    adapter = AgentAdapter(deepseek_api_key="test-key")

    settings = adapter.resolve_deepseek_settings("testgen", "simple pytest for one function")

    assert settings.model == "deepseek-v4-flash"
    assert settings.max_tokens == 65536


async def test_deepseek_routes_complex_cpp_dev_to_v4_pro():
    adapter = AgentAdapter(deepseek_api_key="test-key")
    context = """
## Workspace Context
CMakeLists.txt
include/platform_io/io_utils.h
src/io_factory.cpp
C++ header/source linkage risk
"""

    settings = adapter.resolve_deepseek_settings("dev", context)

    assert settings.model == "deepseek-v4-pro"
    assert settings.max_tokens == 131072


async def test_deepseek_explicit_model_override_disables_complex_routing():
    adapter = AgentAdapter(
        deepseek_api_key="test-key",
        deepseek_model="deepseek-v4-flash",
    )

    settings = adapter.resolve_deepseek_settings("dev", "CMakeLists.txt and complex C++")

    assert settings.model == "deepseek-v4-flash"
