"""Portable text extraction for official Assembly PDFs."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from kasm.core.files import write_atomically

FallbackExtractor = Callable[[Path], str]

_TITLE_LINE = re.compile(r"(?m)^제\s*\d+\s*회\s*국\s*회\s*$")
_SPEAKER_LINE = re.compile(r"(?m)^[ \t]*[○◯●]")


def extract_minutes_text(
    pdf_path: Path,
    text_path: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    fallback_extractor: FallbackExtractor | None = None,
    timeout: float | None = None,
) -> None:
    """Extract minutes with PDFium, the same way on every host.

    Column-preserving extraction shuffles letters in some minutes and drops the space
    after a speaker label, which corrupts quotations and merges speakers.
    """
    try:
        _extract_in_worker("--pdfium-worker", pdf_path, text_path, timeout=timeout)
    except _WorkerFailed:
        extract_pdf_text(
            pdf_path,
            text_path,
            runner=runner,
            fallback_extractor=fallback_extractor,
            timeout=timeout,
        )


def extract_pdf_pages(content: bytes, *, timeout: float | None = None) -> tuple[str, ...]:
    """Return the text of every page of a PDF, blank pages included, read with PDFium."""

    with tempfile.TemporaryDirectory(prefix="kasm-pdf-") as folder:
        pdf_path, pages_path = Path(folder, "source.pdf"), Path(folder, "pages.json")
        pdf_path.write_bytes(content)
        try:
            _extract_in_worker("--pdfium-pages-worker", pdf_path, pages_path, timeout=timeout)
            return tuple(json.loads(pages_path.read_text(encoding="utf-8")))
        except _WorkerFailed:
            return tuple(_pypdf_pages(pdf_path))


def extract_pdf_text(
    pdf_path: Path,
    text_path: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    fallback_extractor: FallbackExtractor | None = None,
    timeout: float | None = None,
) -> None:
    """Prefer Poppler and fall back to pure-Python extraction on serverless hosts."""
    try:
        runner(
            ["pdftotext", "-layout", str(pdf_path), str(text_path)],
            check=True,
            capture_output=True,
            text=True,
            **({"timeout": timeout} if timeout is not None else {}),
        )
        return
    except FileNotFoundError:
        pass
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"pdftotext failed: {exc.stderr.strip()}") from exc
    except subprocess.TimeoutExpired as exc:
        # Poppler can leave a truncated output file when it is terminated.  A
        # later request must extract again instead of treating that partial
        # artifact as a valid cache hit.
        text_path.unlink(missing_ok=True)
        raise RuntimeError("pdftotext exceeded the document extraction deadline") from exc

    if fallback_extractor is None and timeout is not None:
        _extract_in_worker("--pypdf-worker", pdf_path, text_path, timeout=timeout)
        return
    extractor = fallback_extractor or _extract_with_pypdf
    try:
        extracted = extractor(pdf_path)
    except Exception as exc:
        raise RuntimeError(f"Python PDF extraction failed: {exc}") from exc
    if not extracted.strip():
        raise RuntimeError("Python PDF extraction returned no text")
    write_atomically(text_path, extracted.encode("utf-8"))


class _WorkerFailed(RuntimeError):
    """The worker finished without usable text, so another extractor may be tried."""


def _extract_in_worker(
    mode: str,
    pdf_path: Path,
    text_path: Path,
    *,
    timeout: float | None,
) -> None:
    """Run an extractor in a killable process with a hard timeout."""

    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "kasm.adapters.korea.pdf_text",
                mode,
                str(pdf_path),
                str(text_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        text_path.unlink(missing_ok=True)
        raise RuntimeError("Python PDF extraction exceeded the document deadline") from exc
    if completed.returncode != 0:
        text_path.unlink(missing_ok=True)
        detail = " ".join(completed.stderr.split())[:300]
        raise _WorkerFailed("Python PDF extraction failed" + (f": {detail}" if detail else ""))
    if not text_path.exists() or not text_path.read_text(encoding="utf-8").strip():
        text_path.unlink(missing_ok=True)
        raise _WorkerFailed("Python PDF extraction returned no text")


def _extract_with_pdfium(pdf_path: Path) -> str:
    return "\n\f\n".join(page for page in _pdfium_pages(pdf_path) if page.strip())


def _extract_pages_with_pdfium(pdf_path: Path) -> str:
    return json.dumps(_pdfium_pages(pdf_path), ensure_ascii=False)


def _pdfium_pages(pdf_path: Path) -> list[str]:
    import pypdfium2

    document = pypdfium2.PdfDocument(pdf_path)
    try:
        # PDFium reports a hyphen at a line break as U+FFFE.
        pages = [
            page.get_textpage().get_text_range().replace("\r\n", "\n").replace("\ufffe", "-")
            for page in document
        ]
    finally:
        document.close()
    if pages:
        pages[0] = _title_block_first(pages[0])
    return pages


def _title_block_first(page: str) -> str:
    """Put the title and agenda before the speeches when the PDF stores them after."""
    speaker = _SPEAKER_LINE.search(page)
    title = _TITLE_LINE.search(page)
    if speaker is None or title is None or title.start() < speaker.start():
        return page
    return page[title.start() :].rstrip("\n") + "\n" + page[: title.start()]


def _extract_with_pypdf(pdf_path: Path) -> str:
    return "\n\f\n".join(page for page in _pypdf_pages(pdf_path) if page.strip())


def _pypdf_pages(pdf_path: Path) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - packaging protects this path
        raise RuntimeError("pypdf is required when pdftotext is unavailable") from exc

    reader = PdfReader(pdf_path)
    if reader.is_encrypted and reader.decrypt("") == 0:
        raise ValueError("encrypted PDF cannot be opened without a password")
    return [page.extract_text(extraction_mode="layout") or "" for page in reader.pages]


def _worker_main(arguments: list[str]) -> int:
    extractors = {
        "--pdfium-worker": _extract_with_pdfium,
        "--pdfium-pages-worker": _extract_pages_with_pdfium,
        "--pypdf-worker": _extract_with_pypdf,
    }
    if len(arguments) != 3 or arguments[0] not in extractors:
        return 2
    pdf_path = Path(arguments[1])
    text_path = Path(arguments[2])
    try:
        extracted = extractors[arguments[0]](pdf_path)
        if not extracted.strip():
            return 1
        write_atomically(text_path, extracted.encode("utf-8"))
    except Exception as exc:  # pragma: no cover - surfaced by parent process
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through parent process
    raise SystemExit(_worker_main(sys.argv[1:]))
