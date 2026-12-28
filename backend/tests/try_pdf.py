"""Show what our system can read in a PDF. It is free, and saves nothing.

How to run it: uv run python tests/try_pdf.py "/path/to/manual.pdf"
"""

import sys
from pathlib import Path

from backend.business_setup.pdf_text import UnreadableDocumentError, read_pages

try:
    pages = read_pages(Path(sys.argv[1]).read_bytes())
except UnreadableDocumentError as error:
    raise SystemExit(f"Cannot read it: {error}") from error

words = sum(len(page.split()) for page in pages)
empty = [number for number, page in enumerate(pages, start=1) if not page]
print(f"{len(pages)} pages, {words} words. Pages without text: {empty or 'none'}")
print(f"\nThe start of page 1:\n{pages[0][:300]}")
