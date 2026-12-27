"""Buffer channel payloads that arrive while the queue manager is reloading.

QwenPaw's zero-downtime reload sets ``ChannelManager._queue_manager`` to None in
``stop_all()`` and rebuilds it in ``start_all()``. Payloads that arrive in that
window were dropped with a warning, so a reload lost inbound Matrix messages.
This patch defers them (bounded) and replays them once ``start_all()`` has
installed the per-channel enqueue callbacks.

Applied at image build time and kept in the image, so an in-place runtime
upgrade that swaps the wheel can re-apply it.
"""

from importlib.metadata import distribution

MARKER = "# AgentTeams: buffer enqueues while the queue manager reloads."

ANCHOR_INIT = """        self._queue_manager: UnifiedQueueManager | None = None
"""
REPLACEMENT_INIT = """        self._queue_manager: UnifiedQueueManager | None = None
        # AgentTeams: buffer enqueues while the queue manager reloads.
        # Payloads received between stop_all() and start_all(); replayed once
        # the queue manager and the per-channel enqueue callbacks are ready.
        self._pending_enqueues: list[tuple[str, Any]] = []
"""

ANCHOR_ENQUEUE = """        if self._queue_manager is None:
            logger.warning(
                "enqueue: queue_manager not initialized for channel=%s",
                channel_id,
            )
            return
"""
REPLACEMENT_ENQUEUE = """        if self._queue_manager is None:
            pending = getattr(self, "_pending_enqueues", None)
            if pending is None:
                pending = self._pending_enqueues = []
            if len(pending) < 100:
                pending.append((channel_id, payload))
            logger.warning(
                "enqueue: queue_manager not initialized for channel=%s (deferred=%d)",
                channel_id,
                len(pending),
            )
            return
"""

ANCHOR_START = """        for ch in snapshot:
            if getattr(ch, "uses_manager_queue", True):
                ch.set_enqueue(self._make_enqueue_cb(ch.channel))
"""
REPLACEMENT_START = ANCHOR_START + """        pending = getattr(self, "_pending_enqueues", None)
        if pending:
            items = list(pending)
            pending.clear()
            logger.info("enqueue: replaying %d deferred payload(s) after start_all", len(items))
            for pending_channel, pending_payload in items:
                self._enqueue_one(pending_channel, pending_payload)
"""

REPLAY_MARKER = "replaying %d deferred payload(s) after start_all"


def apply_patch(source: str) -> str:
    if MARKER in source:
        return source
    for anchor, label in (
        (ANCHOR_INIT, "__init__"),
        (ANCHOR_ENQUEUE, "_enqueue_one"),
        (ANCHOR_START, "start_all"),
    ):
        if source.count(anchor) != 1:
            raise RuntimeError(f"Unexpected QwenPaw channel manager {label}; review enqueue buffer patch")
    source = source.replace(ANCHOR_INIT, REPLACEMENT_INIT)
    source = source.replace(ANCHOR_ENQUEUE, REPLACEMENT_ENQUEUE)
    return source.replace(ANCHOR_START, REPLACEMENT_START)


def main() -> None:
    package = distribution("qwenpaw")
    path = package.locate_file("qwenpaw/app/channels/manager.py")
    source = path.read_text(encoding="utf-8")
    patched = apply_patch(source)
    if patched != source:
        compile(patched, str(path), "exec")
        path.write_text(patched, encoding="utf-8")
    verify = path.read_text(encoding="utf-8")
    if MARKER not in verify or REPLAY_MARKER not in verify or "_pending_enqueues" not in verify:
        raise RuntimeError("enqueue buffer patch did not apply")


if __name__ == "__main__":
    main()
