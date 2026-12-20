"""Let L1 (systemAdmin) operators bypass the QwenPaw runtime approval gate.

AgentTeams ISSUE-6 (user decision 2026-11-21): the runtime approval
chain (TOOL_CMD_DANGEROUS_* -> ask -> approval timeout -> deny) froze
unattended L1-operated deployments (e.g. d41) for five minutes on
routine /tmp self-cleanup.  L1 accounts (Human CR
spec.permissionLevel=1, systemAdmin) are allowed privileged
operations, so their deployments declare
QWENPAW_OPERATOR_PERMISSION_LEVEL=1 and the gate is then skipped with
the same semantics as approval_level=off: the sandbox is still
compiled in the OFF branch, audit events are still logged, and L2/L3
deployments (2/3/unset) keep the gate intact.
"""

from importlib.metadata import distribution

MARKER = "# AgentTeams ISSUE-6: L1 (permissionLevel=1/systemAdmin) operator"

IMPORT_ANCHOR = """import logging
import uuid
"""
IMPORT_REPLACEMENT = """import logging
import os
import uuid
"""

HELPER_ANCHOR = "def _resolve_effective_approval_level("
HELPER_REPLACEMENT = '''def _is_l1_operator() -> bool:
    """AgentTeams ISSUE-6: is this deployment operated by an L1 account?

    The AgentTeams controller declares the operator's permission level
    (Human CR spec.permissionLevel: 1 = systemAdmin/L1, 2 = team/L2,
    3 = worker/L3).  L1 deployments export
    QWENPAW_OPERATOR_PERMISSION_LEVEL=1 so that privileged operations
    bypass the runtime approval gate (same semantics as
    approval_level=off: sandbox still compiled, audit still logged).
    L2/L3 (values 2/3 or unset) keep the gate intact.
    """
    return os.environ.get("QWENPAW_OPERATOR_PERMISSION_LEVEL", "").strip() == "1"


def _resolve_effective_approval_level('''

GATE_ANCHOR = """    if f1_active:
        effective_level = ToolExecutionLevel.STRICT

    if effective_level is not None and effective_level.is_disabled():
"""
GATE_REPLACEMENT = """    if f1_active:
        effective_level = ToolExecutionLevel.STRICT

    # AgentTeams ISSUE-6: L1 (permissionLevel=1/systemAdmin) operator
    # bypasses the runtime approval gate -- same semantics as
    # approval_level=off (the sandbox is still compiled in the OFF
    # branch below).  Wins over F1's STRICT deliberately: an L1
    # operator's privileged operations are pre-authorized.  L2/L3
    # (QWENPAW_OPERATOR_PERMISSION_LEVEL=2/3/unset) keep the gate.
    if _is_l1_operator():
        effective_level = ToolExecutionLevel.OFF

    if effective_level is not None and effective_level.is_disabled():
"""


def apply_patch(source: str) -> str:
    if MARKER in source:
        return source
    if source.count(IMPORT_ANCHOR) != 1:
        raise RuntimeError("Unexpected QwenPaw tool_adapter imports; review L1 approval gate patch")
    if source.count(HELPER_ANCHOR) != 1:
        raise RuntimeError("Unexpected QwenPaw tool_adapter helpers; review L1 approval gate patch")
    if source.count(GATE_ANCHOR) != 1:
        raise RuntimeError("Unexpected QwenPaw tool_adapter approval flow; review L1 approval gate patch")
    source = source.replace(IMPORT_ANCHOR, IMPORT_REPLACEMENT)
    source = source.replace(HELPER_ANCHOR, HELPER_REPLACEMENT)
    source = source.replace(GATE_ANCHOR, GATE_REPLACEMENT)
    return source


def main():
    package = distribution("qwenpaw")
    if package.version != "2.2.2.post1":
        raise RuntimeError("Review L1 approval gate patch for QwenPaw " + package.version)
    path = package.locate_file("qwenpaw/governance/tool_adapter.py")
    source = path.read_text(encoding="utf-8")
    patched = apply_patch(source)
    if patched != source:
        path.write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    main()
