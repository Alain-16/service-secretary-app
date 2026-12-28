from io import BytesIO

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

MAX_PAGES = 300


class UnreadableDocumentError(Exception):
    """We cannot read this file. The message is for the owner."""


def read_pages(content: bytes) -> list[str]:
    """Return the text of each page. The first item is page 1.

    A page that is a picture, such as a scan, gives an empty text. That is not an
    error: in unit 7, the agent looks at those pages itself.
    """
    try:
        reader = open_pdf(content)
        if len(reader.pages) > MAX_PAGES:
            raise UnreadableDocumentError(
                f"This file has more than {MAX_PAGES} pages. Upload only the part"
                " with your business rules."
            )
        return [clean(page.extract_text()) for page in reader.pages]
    except PyPdfError as error:
        raise UnreadableDocumentError(
            "This file is damaged. Open it on your computer, save it as a PDF"
            " again, and upload that."
        ) from error


def open_pdf(content: bytes) -> PdfReader:
    reader = PdfReader(BytesIO(content))
    # Many files are only protected against changes. Those open with an empty
    # password. decrypt returns 0 if the password is wrong.
    if reader.is_encrypted and not reader.decrypt(""):
        raise UnreadableDocumentError(
            "This file has a password. Save a copy without one, and upload that."
        )
    return reader


def take_pages(content: bytes, numbers: list[int]) -> bytes:
    """Make a small PDF of only these pages. The first page is number 1."""
    reader, writer = open_pdf(content), PdfWriter()
    for number in numbers:
        writer.add_page(reader.pages[number - 1])
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


def clean(text: str) -> str:
    """Remove the characters that PostgreSQL cannot save."""
    without_broken_characters = text.encode("utf-8", errors="ignore").decode()
    return without_broken_characters.replace("\x00", "").strip()
