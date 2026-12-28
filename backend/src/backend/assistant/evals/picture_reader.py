"""Examples for picture_reader."""

from pathlib import Path

from backend.assistant.evals.examples import Example
from backend.assistant.subagents.picture_reader import write_message

# A page of an invented company, slightly crooked like a real scan.
SCAN = Path(__file__).parent / "files" / "price_list_scan.pdf"

PICTURE_READER_EXAMPLES = (
    Example(
        name="a crooked price list",
        message=write_message(SCAN.read_bytes(), [25]),
        expect={"pages": [{"page": 25}]},
        must_say=(
            "Carpet cleaning, up to 3 rooms",
            "120 dollars",
            "85 dollars",
            "35 dollars",
            "30 dollars",
            "at least two days before the visit",
        ),
        has_unknown=False,
    ),
)
