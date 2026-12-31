"""Talk with the receptionist through your microphone. It costs about 7 cents a minute.

How to run it: uv run python tests/try_call.py
Use headphones. Otherwise the receptionist hears its own voice. Ctrl+C hangs up.
"""

import asyncio
import signal
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import AsyncIterator

from backend.assistant.harness.models import create_voice_model
from backend.channels.calls import answer_call
from backend.channels.conversations import list_messages
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.settings import Settings

# 24,000 numbers of 2 bytes per second, one channel, and nothing else.
SOUND = ("-q", "-t", "raw", "-f", "S16_LE", "-r", "24000", "-c", "1")
TENTH_OF_A_SECOND = 4800


class Microphone:
    def __init__(self, ears: Process, mouth: Process) -> None:
        self.ears = ears
        self.mouth = mouth

    async def listen(self) -> AsyncIterator[bytes]:
        while sound := await self.ears.stdout.read(TENTH_OF_A_SECOND):
            yield sound

    async def play(self, sound: bytes) -> None:
        self.mouth.stdin.write(sound)

    async def stop_playing(self) -> None:
        """We cannot, but it is at most half a second."""

    async def hang_up(self) -> None:
        self.ears.terminate()


async def try_call() -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())
    session_factory = create_session_factory(engine)
    # They run in their own group, so Ctrl+C reaches only our own program.
    ears = await asyncio.create_subprocess_exec(
        "arecord", *SOUND, stdout=PIPE, stderr=DEVNULL, start_new_session=True
    )
    mouth = await asyncio.create_subprocess_exec(
        "aplay", *SOUND, stdin=PIPE, stderr=DEVNULL, start_new_session=True
    )
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, ears.terminate)

    print("Connecting... Ctrl+C hangs up.")
    try:
        conversation_id = await answer_call(
            session_factory, create_voice_model(settings), Microphone(ears, mouth)
        )
    finally:
        for program in (ears, mouth):
            if program.returncode is None:
                program.kill()

    print("\nThis was saved:\n")
    async with session_factory() as session:
        for message in await list_messages(session, conversation_id):
            print(f"{message.sender.value}: {message.text}")
    await engine.dispose()


asyncio.run(try_call())
