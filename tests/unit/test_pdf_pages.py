"""Exhaustive research reads PDFs the way the quick answers do, one text per page."""

from __future__ import annotations

import io

import pytest

from kasm.adapters.korea import pdf_text
from kasm.adapters.korea.pdf_text import extract_pdf_pages


def _pdf(*pages: str) -> bytes:
    """Build a small valid PDF; an empty string makes a page without text."""

    bodies: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    bodies.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
        bodies.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        kids.append(len(bodies) + 1)
        bodies.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R"
            b" /Resources << /Font << /F1 3 0 R >> >> >>" % len(bodies)
        )
    references = " ".join(f"{kid} 0 R" for kid in kids).encode()
    bodies[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), references)
    output, offsets = io.BytesIO(b"%PDF-1.4\n"), []
    output.seek(0, io.SEEK_END)
    for number, body in enumerate(bodies, start=1):
        offsets.append(output.tell())
        output.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    start = output.tell()
    output.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1))
    output.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    output.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(bodies) + 1, start)
    )
    return output.getvalue()


def test_a_blank_page_keeps_its_place() -> None:
    pages = extract_pdf_pages(_pdf("first page", "", "third page"), timeout=60)

    assert [page.strip() for page in pages] == ["first page", "", "third page"]


def test_the_other_reader_takes_over_when_the_worker_fails(monkeypatch) -> None:
    def fail(*_args: object, **_options: object) -> None:
        raise pdf_text._WorkerFailed("no usable text")

    monkeypatch.setattr(pdf_text, "_extract_in_worker", fail)

    pages = extract_pdf_pages(_pdf("first page", ""), timeout=60)

    assert [page.strip() for page in pages] == ["first page", ""]


def test_a_damaged_document_is_an_error_and_not_an_empty_text() -> None:
    with pytest.raises(Exception, match=r"."):
        extract_pdf_pages(b"%PDF-1.4\nthis is not a document", timeout=60)
