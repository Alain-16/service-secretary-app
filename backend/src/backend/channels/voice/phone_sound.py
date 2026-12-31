"""Changes sound between the form of a phone and the form of the voice model.

A phone sends 8,000 numbers for each second, and squeezes each number into 1 byte.
That is called mu-law. The model uses 24,000 numbers for each second, of 2 bytes each.
"""

import numpy as np

TIMES_FASTER = 3  # 24,000 / 8,000

# A phone cannot carry high tones. If we just threw away 2 of every 3 numbers, those
# tones would come back as a hiss. So we first mix each number with its neighbours,
# which removes the tones above about 3,600 per second.
_places = np.arange(-24, 25)
_weights = np.sinc(_places * 2 * 3_600 / 24_000) * np.hamming(len(_places))
WEIGHTS = _weights / _weights.sum()


class Smoother:
    """Removes the high tones. It remembers the end of the last piece of sound, so
    you cannot hear where one piece stops and the next one starts."""

    def __init__(self) -> None:
        self.earlier = np.zeros(len(WEIGHTS) - 1)

    def smooth(self, numbers: np.ndarray) -> np.ndarray:
        joined = np.concatenate([self.earlier, numbers])
        self.earlier = joined[-len(self.earlier) :]
        return np.convolve(joined, WEIGHTS, mode="valid")


class FromPhone:
    """What the caller says, on its way to the model."""

    def __init__(self) -> None:
        self.smoother = Smoother()

    def convert(self, sound: bytes) -> bytes:
        numbers = FROM_MU_LAW[np.frombuffer(sound, np.uint8)]
        # Two zeros after every number. The smoother then fills them in.
        spread = np.zeros(len(numbers) * TIMES_FASTER)
        spread[::TIMES_FASTER] = numbers * TIMES_FASTER
        return to_two_bytes(self.smoother.smooth(spread)).tobytes()


class ToPhone:
    """What the receptionist says, on its way to the caller."""

    def __init__(self) -> None:
        self.smoother = Smoother()
        self.rest = b""

    def convert(self, sound: bytes) -> bytes:
        # We need 3 whole numbers of 2 bytes to make one. What is left over waits for
        # the next piece.
        sound = self.rest + sound
        usable = len(sound) - len(sound) % (2 * TIMES_FASTER)
        self.rest = sound[usable:]
        numbers = np.frombuffer(sound[:usable], "<i2")
        smooth = self.smoother.smooth(numbers)
        return squeeze(to_two_bytes(smooth[::TIMES_FASTER])).tobytes()


def to_two_bytes(numbers: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(numbers), -32_768, 32_767).astype("<i2")


# --- Mu-law -------------------------------------------------------------------
# These steps come from the phone standard G.711. Quiet sound is kept precisely, and
# loud sound roughly, because our ears work like that too.


def squeeze(numbers: np.ndarray) -> np.ndarray:
    """Turn numbers of 2 bytes into 1 byte."""
    sizes = np.minimum(np.abs(numbers.astype(np.int32)), 32_635) + 132
    levels = np.floor(np.log2(sizes)).astype(np.int32) - 7
    steps = (sizes >> (levels + 3)) & 15
    signs = np.where(numbers < 0, 128, 0)
    return (255 - (signs | (levels << 4) | steps)).astype(np.uint8)


def unsqueeze(squeezed: np.ndarray) -> np.ndarray:
    """Turn 1 byte back into a number of 2 bytes."""
    turned = 255 - squeezed.astype(np.int32)
    levels = (turned >> 4) & 7
    sizes = ((((turned & 15) << 3) + 132) << levels) - 132
    return np.where(turned & 128, -sizes, sizes)


# There are only 256 possible bytes, so we calculate them once.
FROM_MU_LAW = unsqueeze(np.arange(256))
