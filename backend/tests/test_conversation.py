"""A natural phone call: interruptions, silence and asking for a moment."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from test_calls import Call, call, wait_until  # noqa: F401

from backend.assistant.agents.receptionist.voice import INSTRUCTIONS
from backend.assistant.harness.runners import silence, voice
from backend.assistant.harness.runners.silence import Silence, Step
from backend.channels.models import OwnerMessage

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

A_TENTH = 4800


def truncations(call: Call) -> list[dict[str, Any]]:
    return [
        message
        for message in call.server.received
        if message["type"] == "conversation.item.truncate"
    ]


# --- Interruptions ------------------------------------------------------------


async def test_we_send_the_sound_only_a_little_too_early(call: Call) -> None:
    call.server.tenths = 100  # ten seconds, made at once
    async with call.busy():
        await asyncio.sleep(0.4)
        # About half a second that was heard, and half a second extra.
        assert 5 * A_TENTH <= len(call.line.heard) <= 13 * A_TENTH


async def test_an_interruption_stops_the_sentence(call: Call) -> None:
    call.server.says = ["Hi.", "A long story about our prices.", "Sure, in Kelowna."]
    async with call.busy():
        call.server.tenths = 100
        await call.server.hear("What do you do?")
        await asyncio.sleep(0.5)
        call.server.tenths = 1
        before = call.line.stopped
        await call.server.hear("Sorry, I mean in Kelowna.")
        await wait_until(lambda: call.line.stopped == before + 1)
        heard = len(call.line.heard)
        await asyncio.sleep(0.5)
        # Only the new answer comes, and not the other nine seconds.
        assert len(call.line.heard) <= heard + 2 * A_TENTH
    [cut] = truncations(call)
    assert 0 < cut["audio_end_ms"] < 2000  # so the model knows what was heard
    lines = await call.lines()
    assert ("receptionist", f"A long story about our prices. {voice.INTERRUPTED}") in (
        lines
    )
    assert lines[-1] == ("receptionist", "Sure, in Kelowna.")
    assert (await call.run()).failure is None


async def test_the_answer_to_an_interruption_starts_at_full_speed(call: Call) -> None:
    call.server.tenths = 100
    async with call.busy():
        await asyncio.sleep(0.3)
        await call.server.hear("Wait!")
        await wait_until(lambda: call.line.stopped == 1)
        before = len(call.line.heard)
        await asyncio.sleep(0.2)
        # Again half a second extra, or the caller would hear gaps.
        assert len(call.line.heard) - before >= 5 * A_TENTH


async def test_speaking_after_the_end_of_a_sentence_is_no_interruption(
    call: Call,
) -> None:
    async with call.busy():
        await asyncio.sleep(0.8)
        await call.server.hear("Hello.")
        await asyncio.sleep(0.3)
    assert truncations(call) == []
    assert all(voice.INTERRUPTED not in text for _sender, text in await call.lines())


# --- Silence during a call ----------------------------------------------------


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The same steps, but in a second."""
    steps = [Step(step.after_seconds / 50, step.note) for step in silence.STEPS]
    monkeypatch.setattr(silence, "STEPS", tuple(steps))
    monkeypatch.setattr(silence, "SECONDS_FOR_A_MOMENT", 1.5)
    monkeypatch.setattr(voice, "SECONDS_BETWEEN_CHECKS", 0.02)
    yield


async def test_a_silent_caller_is_asked_twice_and_then_we_hang_up(
    call: Call, quick: None
) -> None:
    call.server.says = ["Hi.", "Still there?", "Can you hear me?", "Goodbye."]
    async with call.busy():
        await wait_until(call.line.hung_up.is_set)
    assert [text for _sender, text in await call.lines()] == [
        "Hi.",
        "Still there?",
        "Can you hear me?",
        "Goodbye.",
    ]
    notes = [step.note for step in silence.STEPS[:3]]
    assert call.told()[1:] == notes
    # The caller heard the goodbye completely.
    assert len(call.line.heard) == 4 * A_TENTH
    run = await call.run()
    assert (run.status, run.failure) == ("finished", None)
    assert await call.rows(OwnerMessage) == []


async def test_somebody_who_speaks_again_is_never_cut_off(
    call: Call, quick: None
) -> None:
    async with call.busy():
        await wait_until(lambda: len(call.told()) == 4)  # we said goodbye
        await call.server.send(
            "input_audio_buffer.speech_started", audio_start_ms=0, item_id="item_x"
        )
        await asyncio.sleep(1)  # they speak for a long time
        assert not call.line.hung_up.is_set()
        await call.server.hear("Sorry, I am back.")
        await wait_until(lambda: len(call.told()) == 5)
        assert call.told()[4] == silence.STEPS[0].note  # it starts again
        assert not call.line.hung_up.is_set()


async def test_a_slow_model_is_not_a_silent_caller(call: Call, quick: None) -> None:
    async with call.busy():
        await wait_until(lambda: len(call.told()) == 3)
        call.server.seconds_to_think = 1  # the goodbye comes late
        await wait_until(call.line.hung_up.is_set)
    # Greeting, two questions and the goodbye: nobody was cut off before it.
    assert len(call.line.heard) == 4 * A_TENTH


async def test_silence_is_also_noticed_after_a_lost_connection(
    call: Call, quick: None
) -> None:
    async with call.busy():
        await call.server.send(
            "input_audio_buffer.speech_started", audio_start_ms=0, item_id="item_x"
        )
        await asyncio.sleep(0.1)
        told = len(call.told())
        await call.server.phone.close(1011)
        await wait_until(lambda: call.server.calls == 2)
        await wait_until(lambda: silence.STEPS[0].note in call.told()[told:])


async def test_who_asks_for_a_moment_gets_it(call: Call, quick: None) -> None:
    call.server.says = ["Hi.", {}, "Take your time."]
    async with call.busy():
        await call.server.hear("One second, I look for the number.")
        await asyncio.sleep(1)
        assert len(call.told()) == 1  # only the greeting
        await wait_until(lambda: len(call.told()) == 2)
    assert (await call.run()).tool_calls[0]["tool"] == "give_a_moment"


async def test_our_own_long_sentence_is_not_silence(call: Call, quick: None) -> None:
    call.server.tenths = 12
    async with call.busy():
        await asyncio.sleep(1)
        assert len(call.told()) == 1


# --- The steps themselves -----------------------------------------------------


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(silence, "monotonic", lambda: now[0])
    return now


def test_the_times_of_the_product_document(clock: list[float]) -> None:
    quiet = Silence()

    def wait(seconds: float) -> Step | None:
        clock[0] += seconds
        return quiet.take_step()

    assert wait(19) is None
    assert wait(1) == silence.STEPS[0]
    assert wait(29) is None
    assert wait(1) == silence.STEPS[1]
    assert wait(39) is None
    assert wait(1) == silence.STEPS[2]
    assert wait(3) == silence.STEPS[3]
    assert 90 <= sum(step.after_seconds for step in silence.STEPS) <= 120


def test_a_moment_is_longer_but_only_once(clock: list[float]) -> None:
    quiet = Silence()
    quiet.needs_a_moment = True
    clock[0] += 74
    assert quiet.take_step() is None
    clock[0] += 1
    assert quiet.take_step() == silence.STEPS[0]
    clock[0] += 30
    assert quiet.take_step() == silence.STEPS[1]
    quiet.caller_starts()
    clock[0] += 500  # a long story
    assert quiet.take_step() is None
    quiet.caller_stops()
    clock[0] += 20
    assert quiet.take_step() == silence.STEPS[0]


def test_the_receptionist_knows_the_tool() -> None:
    assert "give_a_moment" in INSTRUCTIONS
