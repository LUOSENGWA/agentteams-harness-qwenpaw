"""Interruption boundaries for the native tool return journal."""
import asyncio
import copy
import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("agentscope.agent")
from agentscope.message import TextBlock
from agentscope.tool import ToolResponse

from adapter_fixture import HARNESS, core_source

ROOT = core_source()
if str(ROOT / "shared/lib") not in sys.path:
    sys.path.insert(0, str(ROOT / "shared/lib"))

from native_tool_returns import load
from task_recovery import Recovery, RecoveryConflict, RecoveryUnavailable


def load_handler(name):
    if name == "plugin":
        path, module_name = (
            HARNESS / "adapters/matrix/agentteams_matrix/message_execution.py",
            "_staged_plugin_message_execution",
        )
    else:
        path, module_name = (
            ROOT / "shared/lib/qwenpaw_message_execution.py",
            "_staged_shared_message_execution",
        )
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def task_identity():
    return {"task_id": "T", "team_id": "team", "generation": 2,
            "instance_id": "instance", "process_id": "process"}


def recording_owner(order, staged, finished):
    identity = task_identity()

    def begin(actual, calls):
        assert actual == identity and calls[0]["id"] == "write"
        order.append("begin")
        return "op"

    def stage(actual, operation, results):
        assert actual == identity and operation == "op" and results[0]["id"] == "write"
        order.append("stage")
        staged.extend(results)

    def finish(actual, operation, results):
        assert actual == identity and operation == "op"
        assert results == staged
        order.append("finish")
        finished.extend(results)
        return {"execution": {"checkpoint": {"version": 2}}}

    return identity, SimpleNamespace(begin_tools=begin, stage_tools=stage, finish_tools=finish)


def task_call():
    return SimpleNamespace(id="write", name="write_file", input={"path": "output.txt"})


def collect(stream):
    async def run():
        return [item async for item in stream]
    return run()


@pytest.mark.parametrize("handler_name", ["plugin", "shared"])
@pytest.mark.parametrize("outcome", ["success", "error", "read_only_error"])
def test_confirmed_response_is_staged_before_finish(handler_name, outcome):
    module = load_handler(handler_name)
    order, staged, finished = [], [], []
    identity, owner = recording_owner(order, staged, finished)

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success" if outcome == "success" else "error",
                           content=[TextBlock(text="saved")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        items = [item async for item in module.guarded_tool(
            owner, turn, task_call(), invoke, {}, read_only=outcome == "read_only_error")]
        assert len(items) == 1
        assert order == ["begin", "effect", "stage", "finish"]
        assert len(staged) == 1 and staged == finished
        if outcome == "success":
            assert "status" not in staged[0] and "effect" not in staged[0]
        elif outcome == "read_only_error":
            assert staged[0]["status"] == "error" and staged[0]["effect"] == "none"
        else:
            assert staged[0]["status"] == "error" and "effect" not in staged[0]

    asyncio.run(scenario())


@pytest.mark.parametrize("handler_name", ["plugin", "shared"])
@pytest.mark.parametrize("state", ["success", "error"])
@pytest.mark.parametrize("interruption", ["late_timeout", "cancel"])
def test_interruption_after_confirmed_response_preserves_staged_return(handler_name, state, interruption):
    module = load_handler(handler_name)
    order, staged, finished = [], [], []
    identity, owner = recording_owner(order, staged, finished)

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state=state, content=[TextBlock(text="saved")])
        if interruption == "late_timeout":
            raise TimeoutError("stream cleanup failed after the response")
        await asyncio.sleep(60)

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        stream = module.guarded_tool(owner, turn, task_call(), invoke, {})
        if interruption == "late_timeout":
            with pytest.raises(TimeoutError):
                [item async for item in stream]
        else:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(collect(stream), timeout=0.05)
        assert order == ["begin", "effect", "stage"]
        assert len(staged) == 1 and not finished
        if state == "error":
            assert staged[0]["status"] == "error" and "effect" not in staged[0]
        else:
            assert "status" not in staged[0] and "effect" not in staged[0]

    asyncio.run(scenario())


@pytest.mark.parametrize("handler_name", ["plugin", "shared"])
@pytest.mark.parametrize("interruption", ["timeout", "cancel"])
def test_interruption_before_response_leaves_no_staged_return(handler_name, interruption):
    module = load_handler(handler_name)
    order, staged, finished = [], [], []
    identity, owner = recording_owner(order, staged, finished)

    async def invoke(**kwargs):
        order.append("effect")
        if interruption == "timeout":
            raise TimeoutError("unconfirmed effect")
        await asyncio.sleep(60)
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        stream = module.guarded_tool(owner, turn, task_call(), invoke, {})
        if interruption == "timeout":
            with pytest.raises(TimeoutError):
                [item async for item in stream]
        else:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(collect(stream), timeout=0.05)
        assert order == ["begin", "effect"]
        assert not staged and not finished

    asyncio.run(scenario())


@pytest.mark.parametrize("group_stopping", [True, False])
def test_interrupted_tool_response_is_never_staged(group_stopping):
    module = load_handler("plugin")
    order, staged, finished = [], [], []
    identity, owner = recording_owner(order, staged, finished)

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="interrupted", content=[TextBlock(text="cancelled")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock(), "group_stopping": group_stopping}
        stream = module.guarded_tool(owner, turn, task_call(), invoke, {})
        if group_stopping:
            items = [item async for item in stream]
            assert len(items) == 1 and items[0].state == "interrupted"
        else:
            with pytest.raises(RecoveryConflict, match="requires verification"):
                [item async for item in stream]
        assert order == ["begin", "effect"]
        assert not staged and not finished

    asyncio.run(scenario())


@pytest.mark.parametrize("handler_name", ["plugin", "shared"])
def test_message_identity_uses_message_staging_before_finish(handler_name):
    module = load_handler(handler_name)
    identity = {"event_key": "event-key", "generation": 2,
                "instance_id": "instance", "process_id": "process"}
    order, staged = [], []

    def begin(actual, calls):
        assert actual == identity
        order.append("begin")
        return "op"

    def stage(actual, operation, results):
        assert actual == identity and operation == "op"
        order.append("stage")
        staged.extend(results)

    def finish(actual, operation, results):
        assert actual == identity and operation == "op" and results == staged
        order.append("finish")
        return {"checkpoint_digest": "verified"}

    owner = SimpleNamespace(message_begin_tools=begin, message_stage_tools=stage,
                            message_finish_tools=finish)
    call = SimpleNamespace(id="write", name="write_file", input={"path": "output.txt"})

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        items = [item async for item in module.guarded_tool(owner, turn, call, invoke, {})]
        assert len(items) == 1
        assert order == ["begin", "effect", "stage", "finish"]
        assert turn["checkpoint_digest"] == "verified"
        assert len(staged) == 1 and staged[0]["id"] == "write"

    asyncio.run(scenario())


class TaskController:
    def __init__(self, identity):
        self.identity = identity
        self.task = {
            "task_id": identity["task_id"], "status": "in_progress",
            "execution": {
                "generation": identity["generation"], "instance_id": identity["instance_id"],
                "process_id": identity["process_id"], "state": "active",
                "checkpoint": {"version": 3, "completed_steps": ["earlier"]},
            },
        }
        self.writes = []
        self.attempts = []
        self.fail_checkpoint = False

    def snapshot(self):
        return {"instance_id": self.identity["instance_id"],
                "tasks": [{"task": copy.deepcopy(self.task), "team_id": self.identity["team_id"],
                           "etag": "etag"}]}

    def request(self, method, path, body=None, etag=None, **kwargs):
        if method == "GET":
            return self.snapshot()
        if body and body.get("action") == "checkpoint":
            self.attempts.append(copy.deepcopy(body["checkpoint"]))
            if self.fail_checkpoint:
                raise RecoveryUnavailable("checkpoint publication and readback unavailable")
            self.writes.append(copy.deepcopy(body["checkpoint"]))
            self.task["execution"]["checkpoint"] = copy.deepcopy(body["checkpoint"])
            operation = body["checkpoint"].get("operation", {})
            self.task["execution"]["state"] = (
                "needs_verification" if operation.get("state") in {"started", "unknown"} else "active")
            return copy.deepcopy(self.task)
        if body and body.get("action") == "claim":
            return {"task": copy.deepcopy(self.task), "spec": "", "saved_result": ""}
        raise AssertionError("unexpected controller request")


def install_task_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTEAMS_PROCESS_ID", "process")
    monkeypatch.setenv("TEAMHARNESS_RUNTIME_CONFIG", str(tmp_path / "runtime.yaml"))
    monkeypatch.setenv("AGENTTEAMS_STORAGE_PREFIX", "")
    monkeypatch.delenv("AGENTTEAMS_WORKER_NAME", raising=False)


def test_admission_failure_before_dispatch_records_not_dispatched_without_running_body(tmp_path, monkeypatch):
    install_task_environment(tmp_path, monkeypatch)
    identity = task_identity()
    controller = TaskController(identity)
    controller.fail_checkpoint = True
    recovery = Recovery(request=controller.request)
    module = load_handler("plugin")
    order = []

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        with pytest.raises(RecoveryUnavailable):
            [item async for item in module.guarded_tool(recovery, turn, task_call(), invoke, {})]

    asyncio.run(scenario())
    assert order == []
    operation = controller.attempts[0]["operation"]["id"]
    receipt = load(identity, operation)
    assert receipt["results"][0]["isError"] is True
    assert receipt["results"][0]["status"] == "error"
    assert "not dispatched" in receipt["results"][0]["content"][0]["text"]
    assert "effect" not in receipt["results"][0]
    assert controller.writes == []
    assert "operation" not in controller.task["execution"]["checkpoint"]


@pytest.mark.parametrize("interruption", ["late_timeout", "cancel"])
def test_claim_settles_early_staged_return_without_replaying_effect(tmp_path, monkeypatch, interruption):
    install_task_environment(tmp_path, monkeypatch)
    identity = task_identity()
    controller = TaskController(identity)
    recovery = Recovery(request=controller.request)
    module = load_handler("plugin")
    order = []

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])
        if interruption == "late_timeout":
            raise TimeoutError("stream cleanup failed after the response")
        await asyncio.sleep(60)

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        stream = module.guarded_tool(recovery, turn, task_call(), invoke, {})
        if interruption == "late_timeout":
            with pytest.raises(TimeoutError):
                [item async for item in stream]
        else:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(collect(stream), timeout=0.05)

    with patch("task_recovery.subprocess.run") as upload:
        asyncio.run(scenario())
        assert order == ["effect"]
        operation = controller.task["execution"]["checkpoint"]["operation"]["id"]
        stored = load(identity, operation)
        assert stored["results"][0]["id"] == "write"
        assert stored["results"][0]["content"][0]["text"] == "saved"
        assert "status" not in stored["results"][0] and "effect" not in stored["results"][0]
        assert controller.task["execution"]["state"] == "needs_verification"
        claimed = recovery.claim(controller.snapshot(), controller.snapshot()["tasks"][0])
        assert claimed["task"]["execution"]["checkpoint"]["operation"]["state"] == "verified"
        assert claimed["task"]["execution"]["state"] == "active"
        assert len(controller.writes) == 2, "one begin and one verified return; no tool replay"
        assert upload.call_count == 1


def test_interruption_during_tool_body_keeps_the_fence_and_cannot_settle(tmp_path, monkeypatch):
    install_task_environment(tmp_path, monkeypatch)
    identity = task_identity()
    controller = TaskController(identity)
    recovery = Recovery(request=controller.request)
    module = load_handler("plugin")
    order = []

    async def invoke(**kwargs):
        order.append("effect")
        raise TimeoutError("unconfirmed effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])

    with patch("task_recovery.subprocess.run") as upload:
        async def scenario():
            turn = {"identity": identity, "lock": asyncio.Lock()}
            with pytest.raises(TimeoutError):
                [item async for item in module.guarded_tool(recovery, turn, task_call(), invoke, {})]

        asyncio.run(scenario())
        operation = controller.task["execution"]["checkpoint"]["operation"]["id"]
        assert load(identity, operation) is None
        assert controller.task["execution"]["state"] == "needs_verification"
        claimed = recovery.claim(controller.snapshot(), controller.snapshot()["tasks"][0])
        assert claimed["task"]["execution"]["state"] == "needs_verification"
        assert claimed["task"]["execution"]["checkpoint"]["operation"]["state"] == "started"
        assert len(controller.writes) == 1
        assert order == ["effect"]
        assert upload.call_count == 0


def test_complete_response_is_staged_then_verified_without_replay(tmp_path, monkeypatch):
    install_task_environment(tmp_path, monkeypatch)
    identity = task_identity()
    controller = TaskController(identity)
    recovery = Recovery(request=controller.request)
    module = load_handler("plugin")
    order = []

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])

    with patch("task_recovery.subprocess.run") as upload:
        async def scenario():
            turn = {"identity": identity, "lock": asyncio.Lock()}
            items = [item async for item in module.guarded_tool(recovery, turn, task_call(), invoke, {})]
            assert len(items) == 1

        asyncio.run(scenario())
        assert order == ["effect"]
        assert controller.task["execution"]["state"] == "active"
        assert controller.task["execution"]["checkpoint"]["operation"]["state"] == "verified"
        assert len(controller.writes) == 2
        assert upload.call_count == 1
        before = len(controller.writes)
        claimed = recovery.claim(controller.snapshot(), controller.snapshot()["tasks"][0])
        assert claimed["task"]["execution"]["state"] == "active"
        assert len(controller.writes) == before
        assert upload.call_count == 1


@pytest.mark.parametrize("handler_name", ["plugin", "shared"])
def test_output_after_final_result_raises_but_the_confirmed_return_is_staged(handler_name):
    """SDK protocol violation: extra output after the terminal ToolResponse.

    The process raises exactly as before staging and never finishes the
    operation, but the confirmed terminal response is already durably
    staged, so a later claim can settle it instead of leaving the
    operation fenced forever."""
    module = load_handler(handler_name)
    order, staged, finished = [], [], []
    identity, owner = recording_owner(order, staged, finished)

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])
        yield ToolResponse(state="success", content=[TextBlock(text="extra after final")])

    async def scenario():
        turn = {"identity": identity, "lock": asyncio.Lock()}
        with pytest.raises(RecoveryConflict, match="after its final"):
            [item async for item in module.guarded_tool(owner, turn, task_call(), invoke, {})]

    asyncio.run(scenario())
    assert order == ["begin", "effect", "stage"]
    assert not finished
    assert len(staged) == 1 and staged[0]["id"] == "write"


def test_output_after_final_result_settles_through_claim_without_replay(tmp_path, monkeypatch):
    """End-to-end semantics of the accepted boundary on the real recovery
    journal: the turn is aborted by RecoveryConflict, but the claim settles
    the staged receipt through the normal finish API without replaying the
    tool body."""
    install_task_environment(tmp_path, monkeypatch)
    identity = task_identity()
    controller = TaskController(identity)
    recovery = Recovery(request=controller.request)
    module = load_handler("plugin")
    order = []

    async def invoke(**kwargs):
        order.append("effect")
        yield ToolResponse(state="success", content=[TextBlock(text="saved")])
        yield ToolResponse(state="success", content=[TextBlock(text="extra after final")])

    with patch("task_recovery.subprocess.run") as upload:
        async def scenario():
            turn = {"identity": identity, "lock": asyncio.Lock()}
            with pytest.raises(RecoveryConflict, match="after its final"):
                [item async for item in module.guarded_tool(recovery, turn, task_call(), invoke, {})]

        asyncio.run(scenario())
        assert order == ["effect"], "the tool body runs exactly once"
        assert controller.task["execution"]["state"] == "needs_verification"
        claimed = recovery.claim(controller.snapshot(), controller.snapshot()["tasks"][0])
        assert claimed["task"]["execution"]["checkpoint"]["operation"]["state"] == "verified"
        assert claimed["task"]["execution"]["state"] == "active"
        assert len(controller.writes) == 2, "one begin and one verified return; no tool replay"
        assert upload.call_count == 1
