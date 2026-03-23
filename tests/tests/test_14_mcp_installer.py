"""Unit tests for MCP installer: error classification, proxy env, and model validation.

Tests _classify_install_error() patterns, _build_proxy_env() behavior,
InstallMcpServerRequest.timeout_seconds validation, and mcp_install_timeout config.
Runs without a server — pure unit tests importing src.*.
"""

import os

import pytest

from helpers.unit_test_deps import skip_if_deps_missing
skip_if_deps_missing()

from src.mcp_installer import _classify_install_error, _build_proxy_env


# =============================================================================
# Error Classification
# =============================================================================


class TestClassifyInstallError:
    """Tests for _classify_install_error()."""

    # --- Network category ---

    @pytest.mark.parametrize("pattern", [
        "ETIMEDOUT", "ECONNREFUSED", "ECONNRESET", "ENOTFOUND",
        "EAI_AGAIN", "ENETUNREACH", "EHOSTUNREACH",
    ])
    def test_posix_errno_classified_as_network(self, pattern):
        cat, hint = _classify_install_error(f"npm ERR! code {pattern}", "npm")
        assert cat == "network"
        assert "CCAS_UPSTREAM_HTTPS_PROXY" in hint

    @pytest.mark.parametrize("pattern", [
        "ConnectionError", "ConnectTimeoutError", "NewConnectionError",
        "NameResolutionError", "MaxRetryError", "socket.gaierror",
    ])
    def test_python_connection_errors_classified_as_network(self, pattern):
        cat, hint = _classify_install_error(f"pip error: {pattern}: failed", "pip")
        assert cat == "network"

    def test_network_realistic_npm_stderr(self):
        stderr = (
            "npm ERR! code ETIMEDOUT\n"
            "npm ERR! syscall connect\n"
            "npm ERR! errno ETIMEDOUT\n"
            "npm ERR! network request to https://registry.npmjs.org/@scope/pkg failed\n"
        )
        cat, hint = _classify_install_error(stderr, "npm")
        assert cat == "network"
        assert "npm" in hint

    def test_network_realistic_pip_stderr(self):
        stderr = (
            "WARNING: Retrying (Retry(total=0)) after connection broken by "
            "'NewConnectionError': Failed to establish a new connection\n"
            "Could not fetch URL https://pypi.org/simple/pkg/\n"
        )
        cat, hint = _classify_install_error(stderr, "pip")
        assert cat == "network"
        assert "pip" in hint

    # --- TLS category ---

    @pytest.mark.parametrize("pattern", [
        "SELF_SIGNED_CERT_IN_CHAIN",
        "UNABLE_TO_GET_ISSUER_CERT",
        "CERT_HAS_EXPIRED",
        "ERR_TLS_CERT_ALTNAME_INVALID",
    ])
    def test_tls_cert_patterns(self, pattern):
        cat, hint = _classify_install_error(f"npm ERR! {pattern}", "npm")
        assert cat == "tls"
        assert "TLS" in hint

    def test_tls_sslerror_pip(self):
        stderr = "SSLError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
        cat, _ = _classify_install_error(stderr, "pip")
        assert cat == "tls"

    def test_tls_ssl_error_underscore(self):
        cat, _ = _classify_install_error("SSL_ERROR something", "npm")
        assert cat == "tls"

    # --- Not-found category ---

    def test_not_found_npm_e404(self):
        stderr = "npm ERR! E404 Not Found - GET https://registry.npmjs.org/@scope/nonexistent"
        cat, hint = _classify_install_error(stderr, "npm")
        assert cat == "not_found"
        assert "package name" in hint.lower()

    def test_not_found_pip_no_matching_distribution(self):
        stderr = "ERROR: No matching distribution found for nonexistent-pkg"
        cat, _ = _classify_install_error(stderr, "pip")
        assert cat == "not_found"

    def test_not_found_pip_could_not_find_version(self):
        stderr = "ERROR: Could not find a version that satisfies the requirement foo"
        cat, _ = _classify_install_error(stderr, "pip")
        assert cat == "not_found"

    def test_e404_is_npm_only(self):
        """E404 is an npm-specific error code; pip should not match it."""
        cat, _ = _classify_install_error("E404 something", "pip")
        assert cat == "unknown"

    # --- Permission category ---

    @pytest.mark.parametrize("pattern,pkg_manager", [
        ("npm ERR! E401 Unauthorized", "npm"),
        ("npm ERR! E403 Forbidden", "npm"),
        ("401 Unauthorized", "pip"),
        ("403 Forbidden", "pip"),
    ])
    def test_permission_errors(self, pattern, pkg_manager):
        cat, hint = _classify_install_error(pattern, pkg_manager)
        assert cat == "permission"
        assert "authentication" in hint.lower()

    # --- Unknown category ---

    def test_unknown_no_match(self):
        cat, hint = _classify_install_error("some random error output", "npm")
        assert cat == "unknown"
        assert hint == ""

    def test_unknown_empty_stderr(self):
        cat, hint = _classify_install_error("", "npm")
        assert cat == "unknown"
        assert hint == ""

    # --- Case insensitivity ---

    def test_case_insensitive_matching(self):
        cat, _ = _classify_install_error("eTimedOut", "npm")
        assert cat == "network"

    def test_case_insensitive_tls(self):
        cat, _ = _classify_install_error("certificate verify failed", "pip")
        assert cat == "tls"

    # --- Priority ordering ---

    def test_network_takes_priority_over_tls(self):
        """When stderr contains both network and TLS patterns, network wins."""
        stderr = "ETIMEDOUT while connecting via SELF_SIGNED_CERT_IN_CHAIN proxy"
        cat, _ = _classify_install_error(stderr, "npm")
        assert cat == "network"

    def test_network_takes_priority_over_permission(self):
        stderr = "ECONNREFUSED when authenticating: E401 Unauthorized"
        cat, _ = _classify_install_error(stderr, "npm")
        assert cat == "network"

    def test_tls_takes_priority_over_not_found(self):
        stderr = "SSLError during fetch: E404"
        cat, _ = _classify_install_error(stderr, "npm")
        assert cat == "tls"

    # --- Hint includes pkg_manager name ---

    def test_network_hint_includes_npm(self):
        _, hint = _classify_install_error("ETIMEDOUT", "npm")
        assert "npm" in hint

    def test_network_hint_includes_pip(self):
        _, hint = _classify_install_error("ETIMEDOUT", "pip")
        assert "pip" in hint


# =============================================================================
# Proxy Environment
# =============================================================================


class TestBuildProxyEnv:
    """Tests for _build_proxy_env()."""

    def _with_clean_settings(self, monkeypatch, http_proxy="", https_proxy=""):
        """Set CCAS proxy env vars and clear the settings cache."""
        from src.config import get_settings
        get_settings.cache_clear()
        monkeypatch.setenv("CCAS_UPSTREAM_HTTP_PROXY", http_proxy)
        monkeypatch.setenv("CCAS_UPSTREAM_HTTPS_PROXY", https_proxy)

    def _cleanup_settings(self):
        from src.config import get_settings
        get_settings.cache_clear()

    def test_returns_none_when_no_proxy(self, monkeypatch):
        self._with_clean_settings(monkeypatch)
        try:
            result = _build_proxy_env()
            assert result is None
        finally:
            self._cleanup_settings()

    def test_http_proxy_only(self, monkeypatch):
        self._with_clean_settings(monkeypatch, http_proxy="http://proxy:3128")
        try:
            env = _build_proxy_env()
            assert env is not None
            assert env["HTTP_PROXY"] == "http://proxy:3128"
            assert env["http_proxy"] == "http://proxy:3128"
            assert "HTTPS_PROXY" not in env
            assert "https_proxy" not in env
        finally:
            self._cleanup_settings()

    def test_https_proxy_only(self, monkeypatch):
        self._with_clean_settings(monkeypatch, https_proxy="http://proxy:3128")
        try:
            env = _build_proxy_env()
            assert env is not None
            assert env["HTTPS_PROXY"] == "http://proxy:3128"
            assert env["https_proxy"] == "http://proxy:3128"
            assert "HTTP_PROXY" not in env
            assert "http_proxy" not in env
        finally:
            self._cleanup_settings()

    def test_both_proxies(self, monkeypatch):
        self._with_clean_settings(
            monkeypatch,
            http_proxy="http://proxy:3128",
            https_proxy="http://proxy:3129",
        )
        try:
            env = _build_proxy_env()
            assert env is not None
            assert env["HTTP_PROXY"] == "http://proxy:3128"
            assert env["http_proxy"] == "http://proxy:3128"
            assert env["HTTPS_PROXY"] == "http://proxy:3129"
            assert env["https_proxy"] == "http://proxy:3129"
        finally:
            self._cleanup_settings()

    def test_inherits_existing_env_vars(self, monkeypatch):
        self._with_clean_settings(monkeypatch, https_proxy="http://proxy:3128")
        try:
            env = _build_proxy_env()
            assert env is not None
            # PATH should be inherited from os.environ
            assert "PATH" in env
        finally:
            self._cleanup_settings()

    def test_ccas_proxy_overrides_container_env(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "http://old-proxy:1111")
        self._with_clean_settings(monkeypatch, https_proxy="http://new-proxy:2222")
        try:
            env = _build_proxy_env()
            assert env is not None
            assert env["HTTPS_PROXY"] == "http://new-proxy:2222"
            assert env["https_proxy"] == "http://new-proxy:2222"
        finally:
            self._cleanup_settings()


# =============================================================================
# Model Validation
# =============================================================================


class TestInstallMcpServerRequestValidation:
    """Tests for timeout_seconds field on InstallMcpServerRequest."""

    def test_timeout_none_is_valid(self):
        from src.models import InstallMcpServerRequest
        req = InstallMcpServerRequest(package="some-package")
        assert req.timeout_seconds is None

    def test_timeout_within_range_is_valid(self):
        from src.models import InstallMcpServerRequest
        req = InstallMcpServerRequest(package="some-package", timeout_seconds=60)
        assert req.timeout_seconds == 60

    def test_timeout_below_minimum_rejected(self):
        from pydantic import ValidationError
        from src.models import InstallMcpServerRequest
        with pytest.raises(ValidationError):
            InstallMcpServerRequest(package="some-package", timeout_seconds=5)

    def test_timeout_above_maximum_rejected(self):
        from pydantic import ValidationError
        from src.models import InstallMcpServerRequest
        with pytest.raises(ValidationError):
            InstallMcpServerRequest(package="some-package", timeout_seconds=999)

    def test_timeout_at_boundaries(self):
        from src.models import InstallMcpServerRequest
        req_min = InstallMcpServerRequest(package="pkg", timeout_seconds=10)
        assert req_min.timeout_seconds == 10
        req_max = InstallMcpServerRequest(package="pkg", timeout_seconds=600)
        assert req_max.timeout_seconds == 600


# =============================================================================
# Config Default
# =============================================================================


class TestMcpInstallTimeoutConfig:
    """Tests for mcp_install_timeout config field."""

    def test_default_is_59(self, monkeypatch):
        from src.config import get_settings
        get_settings.cache_clear()
        try:
            settings = get_settings()
            assert settings.mcp_install_timeout == 59
        finally:
            get_settings.cache_clear()
