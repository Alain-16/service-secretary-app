"""Makes small PDF files for the tests."""

from io import BytesIO

from pypdf import PdfReader, PdfWriter


def make_pdf(*pages: str) -> bytes:
    """Write a PDF by hand. An empty page gets no text, like a scanned picture."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_numbers = []
    for text in pages:
        draw = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else ""
        objects.append(f"<< /Length {len(draw)} >>\nstream\n{draw}\nendstream")
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            " /Resources << /Font << /F1 3 0 R >> >>"
            f" /Contents {len(objects)} 0 R >>"
        )
        page_numbers.append(len(objects))
    kids = " ".join(f"{number} 0 R" for number in page_numbers)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>"

    file, places = "%PDF-1.4\n", []
    for number, content in enumerate(objects, start=1):
        places.append(len(file))
        file += f"{number} 0 obj\n{content}\nendobj\n"
    table = "".join(f"{place:010} 00000 n \n" for place in places)
    size = len(objects) + 1
    file += f"xref\n0 {size}\n0000000000 65535 f \n{table}"
    file += f"trailer << /Size {size} /Root 1 0 R >>\n"
    file += f"startxref\n{file.index('xref')}\n%%EOF\n"
    return file.encode("latin-1")


def protect(content: bytes, password: str) -> bytes:
    """Protect a PDF. An empty password only forbids changes."""
    writer = PdfWriter(clone_from=PdfReader(BytesIO(content)))
    writer.encrypt(user_password=password, owner_password="only the maker")
    result = BytesIO()
    writer.write(result)
    return result.getvalue()
