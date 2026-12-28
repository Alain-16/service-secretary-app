"""Reads the text of a picture, such as a scan, on our own server.

OCR means "optical character recognition". It costs nothing, and the page does not
leave the client's server. But it must know its limits: read_picture returns None if
the picture is not clear enough. Then an AI model looks at the page.
"""

import logging
import re
from functools import cache
from typing import Any

import numpy as np
import pypdfium2
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

# We read each page twice, at two sizes. OCR can be sure about a mistake: it once read
# "5.40" as "0.46". But it rarely makes the same mistake at another size.
SIZES = (200, 260)  # dots per inch
PDF_POINTS_PER_INCH = 72

# When is a page clear enough? I measured these with good, crooked and blurry pages.
# Every line must be read with at least this certainty.
LOWEST_SCORE = 0.9
# On a blurry page, OCR skips lines without telling us. Then much of the ink is
# outside the lines that it found.
MOST_INK_OUTSIDE = 0.5
# On a page of low quality, words get glued together, such as "carpetcleaningupto".
LONGEST_WORD = 18
# OCR confuses a comma and a point, and 6,187 dollars is not 6.187 dollars. So we
# doubt a point before three digits, and a comma before one or two.
DOUBTFUL_SIGN = re.compile(r"\d\.\d{3}(?!\d)|\d,\d{1,2}(?!\d)")
# A dollar sign can look like a 5 or an 8: "$48.23" became "548.23". So we doubt a
# number that starts with one of these, if nothing says that it is an amount.
DOUBTFUL_START = re.compile(r"(?<![\d$.,:])[58]\d[\d.,]*(?!\d)(?!\s*dollars)")

# For counting ink: a square is written on if some of it is dark, but not all.
SQUARE = 20
DARKER_THAN_PAPER = 40
WRITTEN_ON = (0.04, 0.6)


@cache
def load_ocr() -> Any:
    """Loading takes a second, so do it once. It uses no internet."""
    # Imported here, because the API process never needs this large library.
    from rapidocr import RapidOCR

    return RapidOCR(
        params={
            "Global.log_level": "critical",
            # Leave some of the processor for the rest of the worker.
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        }
    )


def read_picture(content: bytes, number: int) -> str | None:
    """Return the text of one page of a PDF. None means: not clear enough."""
    first = read_once(content, number, SIZES[0])
    if first is None:
        return None  # stop at once: the second reading would only cost time
    second = read_once(content, number, SIZES[1])
    if second is None or numbers_in(first) != numbers_in(second):
        logger.info("The two readings of page %d are different", number)
        return None
    return first


def numbers_in(text: str) -> list[str]:
    return sorted(re.findall(r"\d[\d.,:]*", text))


def read_once(content: bytes, number: int, dots_per_inch: int) -> str | None:
    picture = draw_page(content, number, dots_per_inch)
    found = load_ocr()(np.array(picture))
    if not found.txts:
        # An empty page is fine. But if there is ink, OCR could not read it.
        return "" if measure_ink(picture, []) == 0 else None

    rows = put_in_rows(found.boxes, found.txts)
    if rows is None:
        return None
    text = "\n".join(rows)
    all_ink = max(1, measure_ink(picture, []))
    ink_outside = measure_ink(picture, list(found.boxes)) / all_ink
    is_clear = (
        min(found.scores) >= LOWEST_SCORE
        and ink_outside <= MOST_INK_OUTSIDE
        and not has_glued_words(text)
        and not DOUBTFUL_SIGN.search(text)
        and not DOUBTFUL_START.search(text)
    )
    return text if is_clear else None


def put_in_rows(boxes: np.ndarray, texts: tuple[str, ...]) -> list[str] | None:
    """Put the pieces of text that stand next to each other on one line.

    On a crooked page, OCR gives the cells of a table in the wrong order. Then a price
    would stand next to another service. So we first undo the tilt of the page, and
    then compare the heights. None means that the page lies on its side.
    """
    # Each box has four corners: top left, top right, bottom right, bottom left.
    top, side = boxes[:, 1] - boxes[:, 0], boxes[:, 3] - boxes[:, 0]
    widths, heights = np.hypot(*top.T), np.hypot(*side.T)
    longest = int(np.argmax([len(text) for text in texts]))
    if heights[longest] > widths[longest]:
        return None

    # The widest pieces show the tilt best.
    wide = widths >= np.median(widths)
    tilt = np.median(np.arctan2(top[wide, 1], top[wide, 0]))
    x, y = boxes.mean(axis=1).T
    across = x * np.cos(tilt) + y * np.sin(tilt)
    down = y * np.cos(tilt) - x * np.sin(tilt)

    rows: list[list[int]] = []
    for piece in np.argsort(down):
        # Less than half a line lower than the last piece: still the same row.
        if rows and down[piece] - down[rows[-1][-1]] < heights[piece] / 2:
            rows[-1].append(piece)
        else:
            rows.append([piece])
    return [
        "  ".join(texts[piece] for piece in sorted(row, key=lambda i: across[i]))
        for row in rows
    ]


def draw_page(content: bytes, number: int, dots_per_inch: int) -> Image.Image:
    document = pypdfium2.PdfDocument(content, password="")
    try:
        page = document[number - 1]
        return (
            page.render(scale=dots_per_inch / PDF_POINTS_PER_INCH)
            .to_pil()
            .convert("RGB")
        )
    finally:
        document.close()


def measure_ink(picture: Image.Image, boxes: list[np.ndarray]) -> int:
    """Count the small squares with writing on them, outside of these boxes."""
    grey = np.array(picture.convert("L")).astype(int)
    paper = int(np.median(grey))  # most of a page is empty paper
    dark = abs(grey - paper) > DARKER_THAN_PAPER

    covered = Image.new("L", picture.size, 0)
    for box in boxes:
        ImageDraw.Draw(covered).polygon([tuple(map(float, p)) for p in box], fill=1)
    dark &= np.array(covered) == 0

    rows, columns = (side // SQUARE for side in dark.shape)
    squares = dark[: rows * SQUARE, : columns * SQUARE].reshape(
        rows, SQUARE, columns, SQUARE
    )
    share = squares.mean(axis=(1, 3))
    lowest, highest = WRITTEN_ON
    return int(((share > lowest) & (share < highest)).sum())


def has_glued_words(text: str) -> bool:
    return any(len(word) > LONGEST_WORD for word in re.findall(r"[^\W\d_]+", text))
