"""Build-time patch test: channel manager enqueue buffer (D1).

Offline: exercises ``apply_patch`` against a minimal source carrying the three
real anchors. The installed-package case only reads and skips when qwenpaw is
absent.
"""
from __future__ import annotations

import asyncio
import importlib.util
from unittest.mock import Mock
import unittest
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

QWENPAW = Path(__file__).resolve().parents[1]
PATCH = QWENPAW / "scripts" / "patch-qwenpaw-channel-manager-enqueue-buffer.py"

SOURCE = '''class ChannelManager:
    def __init__(self) -> None:
        self._queue_manager: UnifiedQueueManager | None = None
        self._workspace = None

    def _enqueue_one(self, channel_id: str, payload: Any) -> None:
        if self._queue_manager is None:
            logger.warning(
                "enqueue: queue_manager not initialized for channel=%s",
                channel_id,
            )
            return
        self._queue_manager.enqueue(channel_id, payload)

    async def start_all(self) -> None:
        self._queue_manager = UnifiedQueueManager(consumer_fn=self._consume_queue)
        async with self._lock:
            snapshot = list(self.channels)
        for ch in snapshot:
            if getattr(ch, "uses_manager_queue", True):
                ch.set_enqueue(self._make_enqueue_cb(ch.channel))
'''


def load_patch():
    spec = importlib.util.spec_from_file_location("enqueue_buffer_patch", PATCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EnqueueBufferPatchTest(unittest.TestCase):
    def test_patch_defers_and_replays(self) -> None:
        module = load_patch()
        patched = module.apply_patch(SOURCE)
        self.assertIn(module.MARKER, patched)
        self.assertIn("self._pending_enqueues: list[tuple[str, Any]] = []", patched)
        self.assertIn("pending.append((channel_id, payload))", patched)
        self.assertIn(module.REPLAY_MARKER, patched)
        compile(patched, "manager.py", "exec")

    def test_start_replays_in_order_once(self):
        queue = Mock()
        scope = {"UnifiedQueueManager": lambda **kwargs: queue, "logger": Mock()}
        exec(compile(load_patch().apply_patch(SOURCE), "manager.py", "exec"), scope)
        manager = scope["ChannelManager"]()
        manager._lock = asyncio.Lock()
        manager._consume_queue = Mock()
        manager.channels = []
        manager._enqueue_one("room", "first")
        manager._enqueue_one("room", "second")
        queue.enqueue.assert_not_called()
        asyncio.run(manager.start_all())
        asyncio.run(manager.start_all())
        self.assertEqual([call.args for call in queue.enqueue.call_args_list],
                         [("room", "first"), ("room", "second")])

    def test_patch_is_idempotent(self) -> None:
        module = load_patch()
        once = module.apply_patch(SOURCE)
        self.assertEqual(module.apply_patch(once), once)

    def test_patch_rejects_unexpected_source(self) -> None:
        module = load_patch()
        with self.assertRaises(RuntimeError):
            module.apply_patch("class ChannelManager:\n    pass\n")

    def test_patch_applies_to_installed_package(self) -> None:
        try:
            package = distribution("qwenpaw")
        except PackageNotFoundError:
            self.skipTest("qwenpaw is not installed")
        source = package.locate_file("qwenpaw/app/channels/manager.py").read_text(encoding="utf-8")
        module = load_patch()
        source = module.apply_patch(source)
        compile(source, "manager.py", "exec")
        self.assertIn(module.MARKER, source)
        self.assertIn(module.REPLAY_MARKER, source)


if __name__ == "__main__":
    unittest.main()
