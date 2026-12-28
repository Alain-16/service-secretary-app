"""OCR on our own server: right numbers, right rows, or an honest "not clear"."""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.business_setup import ocr
from backend.business_setup.ocr import (
    DOUBTFUL_SIGN,
    DOUBTFUL_START,
    has_glued_words,
    read_picture,
)

PRICES = {
    "Deep cleaning": "$280",
    "Office cleaning": "$52.50",
    "Inside of the oven": "$35",
    "Late cancellation": "$1,250",
}


def draw_price_list() -> Image.Image:
    picture = Image.new("RGB", (1240, 800), "white")
    draw = ImageDraw.Draw(picture)
    font = ImageFont.load_default(size=30)
    for number, (service, price) in enumerate(PRICES.items()):
        draw.text((100, 100 + number * 80), service, "black", font)
        draw.text((800, 100 + number * 80), price, "black", font)
    return picture


def as_pdf(picture: Image.Image) -> bytes:
    file = BytesIO()
    picture.save(file, "PDF", resolution=150)
    return file.getvalue()


@pytest.mark.parametrize("degrees", [0, 8, -8])
def test_every_price_stays_with_its_own_service(degrees: int) -> None:
    picture = draw_price_list().rotate(
        degrees, fillcolor="white", resample=Image.Resampling.BICUBIC, expand=True
    )
    text = read_picture(as_pdf(picture), 1)
    assert text is not None
    assert text.splitlines() == [f"{name}  {price}" for name, price in PRICES.items()]


def test_an_empty_page_is_not_a_problem() -> None:
    assert read_picture(as_pdf(Image.new("RGB", (1240, 800), "white")), 1) == ""


def test_a_picture_that_is_not_clear() -> None:
    picture = draw_price_list()
    for unclear in (
        picture.filter(ImageFilter.GaussianBlur(9)),
        picture.rotate(90, expand=True),  # it lies on its side
    ):
        assert read_picture(as_pdf(unclear), 1) is None


@pytest.mark.parametrize(
    ("text", "is_doubtful"),
    [
        ("6.187 dollars", True),  # 6,187 or 6.187?
        ("52,50 dollars", True),
        ("6,187 dollars", False),
        ("52.50 dollars, 24 hours", False),
        ("1.2345", False),
    ],
)
def test_a_comma_can_look_like_a_point(text: str, is_doubtful: bool) -> None:
    assert bool(DOUBTFUL_SIGN.search(text)) is is_doubtful


def test_words_that_are_glued_together() -> None:
    assert has_glued_words("carpetcleaninguptothreerooms")
    assert not has_glued_words("carpet cleaning, up to three rooms")


@pytest.mark.parametrize(
    ("text", "is_doubtful"),
    [
        ("Tap repair  548.23", True),  # it was $48.23
        ("Deep cleaning  8280", True),
        ("Tap repair  $548.23", False),
        ("Sofa cleaning  85 dollars", False),
        ("8:00 AM to 5:00 PM", False),
        ("250 dollars, 45 minutes, 1,580.00", False),
    ],
)
def test_a_dollar_sign_can_look_like_a_five(text: str, is_doubtful: bool) -> None:
    assert bool(DOUBTFUL_START.search(text)) is is_doubtful


def test_two_readings_must_give_the_same_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readings = iter(["Tap repair  $5.40", "Tap repair  $0.46"])
    monkeypatch.setattr(ocr, "read_once", lambda *details: next(readings))
    assert read_picture(b"", 1) is None
    readings = iter(["Tap repair  $5.40", "Tap  repair $5.40"])
    assert read_picture(b"", 1) == "Tap repair  $5.40"


def test_it_stops_after_the_first_unclear_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sizes = []

    def unclear(content: bytes, number: int, size: int) -> None:
        sizes.append(size)

    monkeypatch.setattr(ocr, "read_once", unclear)
    assert read_picture(b"", 1) is None
    assert len(sizes) == 1
