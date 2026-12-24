"""The session hub orders events and catches late connections up (RFC-018, #873)."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_forge.orchestration.session_hub import SessionHub


def _collector() -> tuple[list[dict[str, Any]], Any]:
    seen: list[dict[str, Any]] = []

    async def sink(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)  # a real connection yields while it writes
        seen.append(message)

    return seen, sink


def _stamp(text: str) -> Any:
    return lambda seq: {"seq": seq, "text": text}


async def test_concurrent_events_reach_every_follower_in_one_order() -> None:
    hub = SessionHub()
    a, sink_a = _collector()
    b, sink_b = _collector()
    await hub.attach("s", "a", sink_a)
    await hub.attach("s", "b", sink_b)

    await asyncio.gather(*(hub.publish("s", _stamp(f"e{i}")) for i in range(20)))

    assert a == b
    assert [m["seq"] for m in a] == list(range(1, 21))
    assert hub.position("s").seq == 20


async def test_late_joiner_gets_the_running_turn_from_its_start() -> None:
    hub = SessionHub()
    a, sink_a = _collector()
    await hub.attach("s", "a", sink_a)
    await hub.publish("s", _stamp("old turn"))
    hub.mark_turn_start("s")
    await hub.publish("s", _stamp("prompt"), exclude="a")
    await hub.publish("s", _stamp("chunk"))

    b, sink_b = _collector()
    position = await hub.attach("s", "b", sink_b, from_turn_start=True)
    await hub.publish("s", _stamp("next"))

    assert [m["text"] for m in a] == ["old turn", "chunk", "next"]
    assert [m["text"] for m in b] == ["prompt", "chunk", "next"]
    assert position.seq == 3


async def test_resume_sends_only_what_was_missed() -> None:
    hub = SessionHub()
    _, sink_a = _collector()
    await hub.attach("s", "a", sink_a)
    for i in range(3):
        await hub.publish("s", _stamp(f"e{i}"))
    epoch = hub.position("s").epoch
    hub.detach("s", "a")
    await hub.publish("s", _stamp("missed"))

    assert hub.can_resume("s", epoch, 3)
    back, sink_back = _collector()
    await hub.attach("s", "a2", sink_back, after=3)
    assert [m["text"] for m in back] == ["missed"]


async def test_resume_is_refused_when_the_log_no_longer_covers_it() -> None:
    hub = SessionHub(log_size=2)
    for i in range(5):
        await hub.publish("s", _stamp(f"e{i}"))
    epoch = hub.position("s").epoch

    assert hub.can_resume("s", epoch, 3)
    assert not hub.can_resume("s", epoch, 2)  # event 3 was dropped from the log
    assert not hub.can_resume("s", "other-epoch", 4)
    assert not hub.can_resume("s", epoch, 9)  # a number from before a restart
    assert not hub.can_resume("unknown", epoch, 0)


async def test_a_failing_follower_does_not_stop_the_others() -> None:
    hub = SessionHub()

    async def broken(_message: dict[str, Any]) -> None:
        raise ConnectionError("gone")

    seen, sink = _collector()
    await hub.attach("s", "broken", broken)
    await hub.attach("s", "ok", sink)
    await hub.publish("s", _stamp("e"))

    assert [m["text"] for m in seen] == ["e"]


async def test_forget_keeps_a_session_somebody_follows() -> None:
    hub = SessionHub()
    _, sink = _collector()
    hub.states["s"] = object()
    await hub.attach("s", "a", sink)

    hub.forget("s")
    assert "s" in hub.states
    assert hub.detach("s", "a") == 0
    hub.forget("s")
    assert "s" not in hub.states


async def test_the_first_to_join_drives_and_the_seat_empties_when_it_leaves() -> None:
    hub = SessionHub()
    _, sink = _collector()
    await hub.attach("s", "a", sink, name="Ana")
    await hub.attach("s", "b", sink, name="Ben", peer="ben's connection")

    assert [(p.name, p.driving) for p in hub.participants("s")] == [("Ana", True), ("Ben", False)]
    assert hub.peer("s", "b") == "ben's connection"
    assert not hub.drive_if_free("s", "b")

    hub.detach("s", "a")
    assert hub.driver("s") is None
    assert hub.drive_if_free("s", "b")
    assert hub.driver("s") == "b"


async def test_take_over_needs_a_follower() -> None:
    hub = SessionHub()
    _, sink = _collector()
    await hub.attach("s", "a", sink)
    await hub.attach("s", "b", sink)

    assert hub.take_over("s", "b")
    assert hub.driver("s") == "b"
    assert not hub.take_over("s", "stranger")
    assert not hub.take_over("unknown", "a")
    assert hub.driver("s") == "b"
