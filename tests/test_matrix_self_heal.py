"""Tests for the FLAP-DEFECT-20261123 Layer-2 process-level self-healing
supervisor (adapters/matrix/agentteams_matrix/self_heal.py).

self_heal.py has no sibling-module imports (stdlib + httpx only), so it is
loaded directly via importlib from its file path = bypasses the
agentteams_matrix package __init__.py (which imports channel.py -> nio,
not required here).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from unittest import mock

import httpx
import pytest

# --- Load self_heal.py directly (bypass package __init__ which needs nio) ---
_SELF_HEAL_PATH = (
    Path(__file__).parent.parent
    / "adapters" / "matrix" / "agentteams_matrix" / "self_heal.py"
)
_spec = importlib.util.spec_from_file_location("agentteams_matrix_self_heal", _SELF_HEAL_PATH)
sh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sh)


# ---------------------------------------------------------------------------
# _app_base_url
# ---------------------------------------------------------------------------

def test_app_base_url_default_port(monkeypatch):
    monkeypatch.delenv("AGENTTEAMS_CONSOLE_PORT", raising=False)
    assert sh._app_base_url() == "http://127.0.0.1:8088/api"


def test_app_base_url_custom_port(monkeypatch):
    monkeypatch.setenv("AGENTTEAMS_CONSOLE_PORT", "9999")
    assert sh._app_base_url() == "http://127.0.0.1:9999/api"


def test_app_base_url_empty_port_falls_back(monkeypatch):
    monkeypatch.setenv("AGENTTEAMS_CONSOLE_PORT", "")
    assert sh._app_base_url() == "http://127.0.0.1:8088/api"


# ---------------------------------------------------------------------------
# _agent_json_path
# ---------------------------------------------------------------------------

def test_agent_json_path_requires_working_dir(monkeypatch):
    monkeypatch.delenv("QWENPAW_WORKING_DIR", raising=False)
    assert sh._agent_json_path() is None


def test_agent_json_path(monkeypatch, tmp_path):
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    p = sh._agent_json_path()
    assert p is not None
    assert p == tmp_path / "workspaces" / "default" / "agent.json"


# ---------------------------------------------------------------------------
# _desired_channel_enabled
# ---------------------------------------------------------------------------

def _write_agent_json(tmp_path: Path, data: dict) -> Path:
    agent_json = tmp_path / "workspaces" / "default" / "agent.json"
    agent_json.parent.mkdir(parents=True, exist_ok=True)
    agent_json.write_text(json.dumps(data), encoding="utf-8")
    return agent_json


def test_desired_enabled_full_token(monkeypatch, tmp_path):
    _write_agent_json(tmp_path, {"channels": {"agentteams_matrix": {"enabled": True, "homeserver": "http://hs", "access_token": "tok"}}})
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is True


def test_desired_enabled_with_password(monkeypatch, tmp_path):
    _write_agent_json(tmp_path, {"channels": {"agentteams_matrix": {"enabled": True, "homeserver": "http://hs", "password": "pw"}}})
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is True


def test_desired_disabled_no_homeserver(monkeypatch, tmp_path):
    _write_agent_json(tmp_path, {"channels": {"agentteams_matrix": {"enabled": True, "access_token": "tok"}}})
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is False


def test_desired_disabled_not_enabled(monkeypatch, tmp_path):
    _write_agent_json(tmp_path, {"channels": {"agentteams_matrix": {"enabled": False, "homeserver": "http://hs", "access_token": "tok"}}})
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is False


def test_desired_disabled_no_channel_key(monkeypatch, tmp_path):
    _write_agent_json(tmp_path, {"channels": {}})
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is False


def test_desired_disabled_missing_file(monkeypatch, tmp_path):
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is False


def test_desired_disabled_malformed_json(monkeypatch, tmp_path):
    agent_json = tmp_path / "workspaces" / "default" / "agent.json"
    agent_json.parent.mkdir(parents=True, exist_ok=True)
    agent_json.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(tmp_path))
    assert sh._desired_channel_enabled() is False


def test_desired_disabled_no_working_dir(monkeypatch):
    monkeypatch.delenv("QWENPAW_WORKING_DIR", raising=False)
    assert sh._desired_channel_enabled() is False


# ---------------------------------------------------------------------------
# _channel_reportedly_running (mock httpx)
# ---------------------------------------------------------------------------

def _mock_httpx_response(status_code: int, json_data=None) -> httpx.Response:
    r = mock.Mock(spec=httpx.Response)
    r.status_code = status_code
    if json_data is not None:
        r.json.return_value = json_data
    else:
        r.json.side_effect = Exception("no json")
    r.text = ""
    return r


@pytest.mark.asyncio
async def test_channel_running_healthy():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(200, {"status": "healthy"})
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is True


@pytest.mark.asyncio
async def test_channel_running_unhealthy():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(200, {"status": "unhealthy"})
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is False


@pytest.mark.asyncio
async def test_channel_running_404():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(404)
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is False


@pytest.mark.asyncio
async def test_channel_running_503():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(503)
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is False


@pytest.mark.asyncio
async def test_channel_running_network_exception_inconclusive():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.side_effect = httpx.ConnectError("boom")
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is True  # inconclusive -> do not act


@pytest.mark.asyncio
async def test_channel_running_other_status_inconclusive():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(500)
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is True  # non-200/404/503 -> inconclusive


@pytest.mark.asyncio
async def test_channel_running_invalid_json_inconclusive():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.get.return_value = _mock_httpx_response(200)  # json() raises
    result = await sh._channel_reportedly_running(http, "http://x/api")
    assert result is True


# ---------------------------------------------------------------------------
# _request_channel_restart (mock httpx)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_request_restart_success():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.post.return_value = _mock_httpx_response(200, {"ok": True})
    result = await sh._request_channel_restart(http, "http://x/api")
    assert result is True


@pytest.mark.asyncio
async def test_request_restart_non_200():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.post.return_value = _mock_httpx_response(500)
    result = await sh._request_channel_restart(http, "http://x/api")
    assert result is False


@pytest.mark.asyncio
async def test_request_restart_network_exception():
    http = mock.AsyncMock(spec=httpx.AsyncClient)
    http.post.side_effect = httpx.ConnectError("boom")
    result = await sh._request_channel_restart(http, "http://x/api")
    assert result is False


# ---------------------------------------------------------------------------
# start_supervisor / stop_supervisor (idempotency + no-loop guard)
# ---------------------------------------------------------------------------

def test_start_supervisor_no_running_loop_noop():
    """No running event loop = supervisor NOT started (warns, does not raise).

    This is the FLAP-DEFECT prevention path: a silently un-started supervisor
    must be logged loudly, never crash the plugin startup.
    """
    old_task = sh._supervisor_task
    sh._supervisor_task = None
    try:
        sh.start_supervisor()  # no event loop in this sync test context
        assert sh._supervisor_task is None  # not started, no exception
    finally:
        sh._supervisor_task = old_task


@pytest.mark.asyncio
async def test_start_supervisor_idempotent():
    """Within a running loop: first call creates the task; second is a no-op."""
    old_task = sh._supervisor_task
    sh._supervisor_task = None
    try:
        sh.start_supervisor()
        first = sh._supervisor_task
        assert first is not None and not first.done()
        sh.start_supervisor()  # idempotent = same task, no duplicate
        assert sh._supervisor_task is first
        first.cancel()
    finally:
        sh._supervisor_task = old_task
