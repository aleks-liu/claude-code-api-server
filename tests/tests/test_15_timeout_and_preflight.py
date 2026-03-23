"""Unit tests for proactive timeout and pre-flight API connectivity check.

Tests two features added to claude_runner.py:
- Layer 1: asyncio.timeout() wrapping the SDK execution block
- Layer 3: _preflight_api_check() HTTP connectivity verification

Runs without a server or AI — pure unit tests with mocked dependencies.
"""

import asyncio
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helpers.unit_test_deps import skip_if_deps_missing
skip_if_deps_missing()

import httpx

from src.claude_runner import ClaudeResult, ClaudeRunner, ExecutionError
from src.config import Settings
from src.models import JobMeta, JobStatus


# =============================================================================
# Helpers
# =============================================================================


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    """Create a Settings instance with sensible test defaults."""
    defaults = dict(
        data_dir=tmp_path,
        enable_bwrap_sandbox=False,
        sandbox_network_enabled=False,
        preflight_url="https://api.anthropic.com",
        preflight_timeout=5,
        upstream_http_proxy="",
        upstream_https_proxy="",
        max_concurrent_jobs=2,
        rate_limit_rpm=0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _make_job_meta(timeout_seconds: int = 60, **overrides) -> JobMeta:
    """Create a minimal JobMeta for testing."""
    defaults = dict(
        job_id="job_test00000001",
        client_id="test-client",
        status=JobStatus.RUNNING,
        created_at=datetime(2026, 1, 1),
        started_at=datetime(2026, 1, 1),
        prompt="test prompt",
        timeout_seconds=timeout_seconds,
        model="claude-sonnet-4-6",
    )
    defaults.update(overrides)
    return JobMeta(**defaults)


# =============================================================================
# Pre-flight Config Validation
# =============================================================================


class TestPreflightConfig:
    """Tests for pre-flight check configuration settings."""

    def test_default_values(self, tmp_path):
        s = _make_settings(tmp_path)
        assert s.preflight_url == "https://api.anthropic.com"
        assert s.preflight_timeout == 5

    def test_custom_url(self, tmp_path):
        s = _make_settings(tmp_path, preflight_url="https://custom.api.example.com")
        assert s.preflight_url == "https://custom.api.example.com"

    def test_empty_url_allowed(self, tmp_path):
        s = _make_settings(tmp_path, preflight_url="")
        assert s.preflight_url == ""

    def test_timeout_minimum_bound(self):
        with pytest.raises(Exception):
            Settings(preflight_timeout=0)

    def test_timeout_maximum_bound(self):
        with pytest.raises(Exception):
            Settings(preflight_timeout=31)

    def test_timeout_within_bounds(self, tmp_path):
        s = _make_settings(tmp_path, preflight_timeout=1)
        assert s.preflight_timeout == 1
        s = _make_settings(tmp_path, preflight_timeout=30)
        assert s.preflight_timeout == 30


# =============================================================================
# Pre-flight API Check — Unit Tests
# =============================================================================


class TestPreflightApiCheck:
    """Tests for ClaudeRunner._preflight_api_check()."""

    def _make_runner(self, tmp_path: Path, **settings_overrides) -> ClaudeRunner:
        """Create a ClaudeRunner with mocked dependencies for pre-flight testing."""
        settings = _make_settings(tmp_path, **settings_overrides)
        with patch("src.claude_runner.ClaudeRunner._check_sdk_available", return_value=True), \
             patch("src.claude_runner.ClaudeRunner._check_bwrap_status"), \
             patch("src.claude_runner.ClaudeRunner._check_upstream_proxy_config"):
            runner = ClaudeRunner(settings=settings)
        return runner

    # ---- Disabled ----

    @pytest.mark.asyncio
    async def test_disabled_when_url_empty(self, tmp_path):
        runner = self._make_runner(tmp_path, preflight_url="")
        # Should return without making any HTTP request
        await runner._preflight_api_check("job_test")

    @pytest.mark.asyncio
    async def test_disabled_when_url_whitespace(self, tmp_path):
        runner = self._make_runner(tmp_path, preflight_url="   ")
        await runner._preflight_api_check("job_test")

    # ---- Success ----

    @pytest.mark.asyncio
    async def test_passes_on_200(self, tmp_path):
        runner = self._make_runner(tmp_path)
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

    @pytest.mark.asyncio
    async def test_passes_on_401(self, tmp_path):
        """Any HTTP response means the server is reachable — even 401."""
        runner = self._make_runner(tmp_path)
        mock_response = MagicMock()
        mock_response.status_code = 401

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

    @pytest.mark.asyncio
    async def test_passes_on_404(self, tmp_path):
        runner = self._make_runner(tmp_path)
        mock_response = MagicMock()
        mock_response.status_code = 404

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

    # ---- Failures ----

    @pytest.mark.asyncio
    async def test_fails_on_timeout(self, tmp_path):
        runner = self._make_runner(tmp_path)

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(
                side_effect=httpx.ConnectTimeout("timed out")
            )
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            with pytest.raises(ExecutionError, match="timed out"):
                await runner._preflight_api_check("job_test")

    @pytest.mark.asyncio
    async def test_fails_on_connect_error(self, tmp_path):
        runner = self._make_runner(tmp_path)

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(
                side_effect=httpx.ConnectError("Connection refused")
            )
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            with pytest.raises(ExecutionError, match="cannot connect"):
                await runner._preflight_api_check("job_test")

    @pytest.mark.asyncio
    async def test_fails_on_generic_http_error(self, tmp_path):
        runner = self._make_runner(tmp_path)

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(
                side_effect=httpx.HTTPError("something broke")
            )
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            with pytest.raises(ExecutionError, match="something broke"):
                await runner._preflight_api_check("job_test")

    # ---- Error message quality ----

    @pytest.mark.asyncio
    async def test_error_message_contains_url(self, tmp_path):
        runner = self._make_runner(
            tmp_path, preflight_url="https://custom.example.com"
        )

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(
                side_effect=httpx.ConnectTimeout("timed out")
            )
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            with pytest.raises(ExecutionError) as exc_info:
                await runner._preflight_api_check("job_test")

            assert "custom.example.com" in str(exc_info.value)

    # ---- Proxy selection ----

    @pytest.mark.asyncio
    async def test_uses_https_proxy_for_https_url(self, tmp_path):
        runner = self._make_runner(
            tmp_path,
            preflight_url="https://api.anthropic.com",
            upstream_https_proxy="http://proxy.corp:3128",
        )
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

            # Verify proxy was passed to AsyncClient
            call_kwargs = MockClient.call_args.kwargs
            assert call_kwargs["proxy"] == "http://proxy.corp:3128"

    @pytest.mark.asyncio
    async def test_uses_http_proxy_for_http_url(self, tmp_path):
        runner = self._make_runner(
            tmp_path,
            preflight_url="http://api.example.com",
            upstream_http_proxy="http://proxy.corp:3128",
        )
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

            call_kwargs = MockClient.call_args.kwargs
            assert call_kwargs["proxy"] == "http://proxy.corp:3128"

    @pytest.mark.asyncio
    async def test_no_proxy_when_not_configured(self, tmp_path):
        runner = self._make_runner(tmp_path)
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

            call_kwargs = MockClient.call_args.kwargs
            assert call_kwargs["proxy"] is None

    @pytest.mark.asyncio
    async def test_https_proxy_not_used_for_http_url(self, tmp_path):
        """HTTPS proxy should not be used when the check URL is HTTP."""
        runner = self._make_runner(
            tmp_path,
            preflight_url="http://api.example.com",
            upstream_https_proxy="http://proxy.corp:3128",
            upstream_http_proxy="",
        )
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.AsyncClient") as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.head = AsyncMock(return_value=mock_response)
            mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = mock_client_instance

            await runner._preflight_api_check("job_test")

            call_kwargs = MockClient.call_args.kwargs
            assert call_kwargs["proxy"] is None


# =============================================================================
# Proactive Timeout — Unit Tests
# =============================================================================


def _patch_execute_dependencies():
    """Return a context manager that patches all _execute() dependencies
    needed to reach the SDK execution block.

    Patches: profile manager, auth manager, permission handler,
    MCP manager/loader, preflight check.
    """
    from contextlib import ExitStack

    stack = ExitStack()

    # Profile manager — return a mock profile
    mock_profile = MagicMock()
    mock_profile.name = "test"
    mock_profile.denied_tools = []
    mock_profile.allowed_mcp_servers = None
    mock_profile.has_network_restrictions = MagicMock(return_value=False)
    mock_profile.network = None

    mock_pm = MagicMock()
    mock_pm.get_profile.return_value = mock_profile
    mock_pm.get_default_profile.return_value = mock_profile

    stack.enter_context(
        patch("src.claude_runner.get_profile_manager", return_value=mock_pm)
    )

    # Auth manager (for _resolve_client_profile)
    mock_auth = MagicMock()
    mock_auth.get_client.return_value = None
    stack.enter_context(
        patch("src.claude_runner.ClaudeRunner._resolve_client_profile", return_value=None)
    )

    # Permission handler
    stack.enter_context(
        patch("src.claude_runner.create_permission_handler", return_value=MagicMock())
    )

    # MCP config
    from src.mcp_loader import McpConfig
    stack.enter_context(
        patch("src.claude_runner.McpManager")
    )
    stack.enter_context(
        patch("src.claude_runner.load_mcp_config", return_value=McpConfig())
    )

    # Pre-flight check — skip (tested separately)
    stack.enter_context(
        patch.object(ClaudeRunner, "_preflight_api_check", new_callable=AsyncMock)
    )

    return stack


class TestProactiveTimeout:
    """Tests for asyncio.timeout() wrapping the SDK execution block."""

    def _make_runner(self, tmp_path: Path) -> ClaudeRunner:
        settings = _make_settings(tmp_path, preflight_url="")
        with patch("src.claude_runner.ClaudeRunner._check_sdk_available", return_value=True), \
             patch("src.claude_runner.ClaudeRunner._check_bwrap_status"), \
             patch("src.claude_runner.ClaudeRunner._check_upstream_proxy_config"):
            runner = ClaudeRunner(settings=settings)
        return runner

    @pytest.mark.asyncio
    async def test_hard_timeout_when_sdk_hangs(self, tmp_path):
        """When the SDK produces no messages, asyncio.timeout() fires
        and the job result has is_timeout=True."""
        runner = self._make_runner(tmp_path)
        job_meta = _make_job_meta(timeout_seconds=2)

        # Create job directory
        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        # Mock SDK client that hangs forever on receive_response
        async def _hanging_receive():
            """Async generator that blocks indefinitely."""
            await asyncio.Event().wait()
            yield  # unreachable, makes this an async generator

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hanging_receive
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls)
            )

            start = time.monotonic()
            result = await runner.run(
                job_meta=job_meta,
                job_dir=job_dir,
                anthropic_key="sk-ant-test-dummy",
            )
            elapsed = time.monotonic() - start

        assert result.is_timeout is True
        assert result.is_error is False  # timeout is not a generic error
        # Should complete within timeout + small overhead, not hang
        assert elapsed < job_meta.timeout_seconds + 5

    @pytest.mark.asyncio
    async def test_normal_completion_before_timeout(self, tmp_path):
        """When the SDK completes normally, no timeout fires."""
        runner = self._make_runner(tmp_path)
        job_meta = _make_job_meta(timeout_seconds=30)

        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        # Import real SDK types for message construction
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        # Mock SDK client that yields messages immediately
        async def _normal_receive():
            yield AssistantMessage(
                content=[TextBlock(text="I am working.")],
                model="claude-sonnet-4-6",
            )
            yield ResultMessage(
                subtype="result",
                duration_ms=100,
                duration_api_ms=80,
                is_error=False,
                num_turns=1,
                session_id="test-session",
                total_cost_usd=0.001,
            )

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _normal_receive

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls)
            )

            result = await runner.run(
                job_meta=job_meta,
                job_dir=job_dir,
                anthropic_key="sk-ant-test-dummy",
            )

        assert result.is_timeout is False
        assert result.is_error is False
        assert "I am working." in result.output_text
        assert result.cost_usd == 0.001
        assert result.num_turns == 1

    @pytest.mark.asyncio
    async def test_timeout_sets_is_timeout_not_is_error(self, tmp_path):
        """TimeoutError should set is_timeout=True but NOT is_error=True.
        This ensures the job is marked TIMEOUT (not FAILED) in the
        execute_job_background() caller."""
        runner = self._make_runner(tmp_path)
        job_meta = _make_job_meta(timeout_seconds=1)

        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        async def _hanging_receive():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hanging_receive
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls)
            )

            result = await runner.run(
                job_meta=job_meta,
                job_dir=job_dir,
                anthropic_key="sk-ant-test-dummy",
            )

        assert result.is_timeout is True
        assert result.is_error is False
        assert result.error is None

    @pytest.mark.asyncio
    async def test_sdk_exception_sets_is_error(self, tmp_path):
        """A non-timeout SDK exception should set is_error=True
        (not is_timeout)."""
        runner = self._make_runner(tmp_path)
        job_meta = _make_job_meta(timeout_seconds=30)

        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        mock_client = AsyncMock()
        mock_client.query = AsyncMock(side_effect=RuntimeError("SDK exploded"))

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls)
            )

            result = await runner.run(
                job_meta=job_meta,
                job_dir=job_dir,
                anthropic_key="sk-ant-test-dummy",
            )

        assert result.is_error is True
        assert result.is_timeout is False
        assert "SDK exploded" in result.error


# =============================================================================
# Proxy Env Var Injection — Unit Tests
# =============================================================================


class TestProxyEnvVarInjection:
    """Tests that CCAS_UPSTREAM_*_PROXY settings are propagated as
    standard HTTPS_PROXY/HTTP_PROXY env vars to the CLI subprocess."""

    def _make_runner(self, tmp_path: Path, **overrides) -> ClaudeRunner:
        settings = _make_settings(tmp_path, preflight_url="", **overrides)
        with patch("src.claude_runner.ClaudeRunner._check_sdk_available", return_value=True), \
             patch("src.claude_runner.ClaudeRunner._check_bwrap_status"), \
             patch("src.claude_runner.ClaudeRunner._check_upstream_proxy_config"):
            return ClaudeRunner(settings=settings)

    def _run_and_capture_env(self, runner, tmp_path, job_meta):
        """Run a job with a mock SDK and return the env dict passed to
        ClaudeAgentOptions."""
        import asyncio

        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        captured_env = {}

        original_init = None

        def _capture_options(*args, **kwargs):
            """Intercept ClaudeAgentOptions to capture the env dict."""
            captured_env.update(kwargs.get("env", {}))
            return MagicMock(**kwargs)

        async def _hanging():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hanging
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls)
            )
            stack.enter_context(
                patch("claude_agent_sdk.ClaudeAgentOptions", side_effect=_capture_options)
            )

            asyncio.get_event_loop().run_until_complete(
                runner.run(
                    job_meta=job_meta,
                    job_dir=job_dir,
                    anthropic_key="sk-ant-test-dummy",
                )
            )

        return captured_env

    @pytest.mark.asyncio
    async def test_https_proxy_injected(self, tmp_path):
        """When CCAS_UPSTREAM_HTTPS_PROXY is set, HTTPS_PROXY and
        https_proxy are in the CLI env."""
        runner = self._make_runner(
            tmp_path, upstream_https_proxy="http://proxy.corp:3128"
        )
        job_meta = _make_job_meta(timeout_seconds=1)
        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        captured = {}

        def _capture_opts(*args, **kwargs):
            captured.update(kwargs.get("env", {}))
            return MagicMock(**kwargs)

        async def _hang():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hang
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls))
            stack.enter_context(patch("claude_agent_sdk.ClaudeAgentOptions", side_effect=_capture_opts))

            await runner.run(job_meta=job_meta, job_dir=job_dir, anthropic_key="sk-ant-test-dummy")

        assert captured["HTTPS_PROXY"] == "http://proxy.corp:3128"
        assert captured["https_proxy"] == "http://proxy.corp:3128"
        assert "HTTP_PROXY" not in captured
        assert "http_proxy" not in captured

    @pytest.mark.asyncio
    async def test_http_proxy_injected(self, tmp_path):
        """When CCAS_UPSTREAM_HTTP_PROXY is set, HTTP_PROXY and
        http_proxy are in the CLI env."""
        runner = self._make_runner(
            tmp_path, upstream_http_proxy="http://proxy.corp:3128"
        )
        job_meta = _make_job_meta(timeout_seconds=1)
        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        captured = {}

        def _capture_opts(*args, **kwargs):
            captured.update(kwargs.get("env", {}))
            return MagicMock(**kwargs)

        async def _hang():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hang
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls))
            stack.enter_context(patch("claude_agent_sdk.ClaudeAgentOptions", side_effect=_capture_opts))

            await runner.run(job_meta=job_meta, job_dir=job_dir, anthropic_key="sk-ant-test-dummy")

        assert captured["HTTP_PROXY"] == "http://proxy.corp:3128"
        assert captured["http_proxy"] == "http://proxy.corp:3128"
        assert "HTTPS_PROXY" not in captured
        assert "https_proxy" not in captured

    @pytest.mark.asyncio
    async def test_both_proxies_injected(self, tmp_path):
        """When both upstream proxies are set, all four vars are present."""
        runner = self._make_runner(
            tmp_path,
            upstream_https_proxy="http://proxy.corp:3128",
            upstream_http_proxy="http://proxy.corp:8080",
        )
        job_meta = _make_job_meta(timeout_seconds=1)
        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        captured = {}

        def _capture_opts(*args, **kwargs):
            captured.update(kwargs.get("env", {}))
            return MagicMock(**kwargs)

        async def _hang():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hang
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls))
            stack.enter_context(patch("claude_agent_sdk.ClaudeAgentOptions", side_effect=_capture_opts))

            await runner.run(job_meta=job_meta, job_dir=job_dir, anthropic_key="sk-ant-test-dummy")

        assert captured["HTTPS_PROXY"] == "http://proxy.corp:3128"
        assert captured["https_proxy"] == "http://proxy.corp:3128"
        assert captured["HTTP_PROXY"] == "http://proxy.corp:8080"
        assert captured["http_proxy"] == "http://proxy.corp:8080"

    @pytest.mark.asyncio
    async def test_no_proxy_when_not_configured(self, tmp_path):
        """When no upstream proxy is configured, no proxy vars are injected."""
        runner = self._make_runner(tmp_path)
        job_meta = _make_job_meta(timeout_seconds=1)
        job_dir = tmp_path / "jobs" / job_meta.job_id
        (job_dir / "input").mkdir(parents=True)
        (job_dir / "output").mkdir(parents=True)

        captured = {}

        def _capture_opts(*args, **kwargs):
            captured.update(kwargs.get("env", {}))
            return MagicMock(**kwargs)

        async def _hang():
            await asyncio.Event().wait()
            yield

        mock_client = AsyncMock()
        mock_client.query = AsyncMock()
        mock_client.receive_response = _hang
        mock_client.interrupt = AsyncMock()

        mock_sdk_cls = MagicMock()
        mock_sdk_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_sdk_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with _patch_execute_dependencies() as stack:
            stack.enter_context(patch("claude_agent_sdk.ClaudeSDKClient", mock_sdk_cls))
            stack.enter_context(patch("claude_agent_sdk.ClaudeAgentOptions", side_effect=_capture_opts))

            await runner.run(job_meta=job_meta, job_dir=job_dir, anthropic_key="sk-ant-test-dummy")

        assert "HTTPS_PROXY" not in captured
        assert "https_proxy" not in captured
        assert "HTTP_PROXY" not in captured
        assert "http_proxy" not in captured
        assert "ANTHROPIC_API_KEY" in captured
