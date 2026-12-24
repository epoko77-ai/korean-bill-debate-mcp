from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kasm import __version__
from kasm.adapters.korea.fetcher import MinutesFetcher
from kasm.adapters.korea.pdf_text import _title_block_first


class Response:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self.raw


def test_fetches_only_official_pdf_and_extracts_text(tmp_path: Path) -> None:
    requests = []
    runner_options = []

    def opener(request, **_kwargs):
        requests.append(request)
        return Response(b"%PDF-1.4 fixture")

    def runner(command, **kwargs):
        runner_options.append(kwargs)
        Path(command[-1]).write_text("○위원장 홍길동  개의합니다.", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    fetcher = MinutesFetcher(tmp_path, opener=opener, runner=runner)
    result = fetcher.fetch(
        "https://record.assembly.go.kr/assembly/viewer/minutes/download/pdf.do?id=1"
    )
    assert result.text.startswith("○위원장")
    assert result.source_hash
    assert requests[0].headers["Referer"] == "https://open.assembly.go.kr/"
    assert requests[0].headers["User-agent"] == (
        f"Mozilla/5.0 (compatible; KASM/{__version__})"
    )
    assert runner_options[0]["timeout"] == 60.0


def test_pdf_extraction_timeout_is_reported_as_bounded_failure(tmp_path: Path) -> None:
    def timeout_runner(command, **_kwargs):
        Path(command[-1]).write_text("partial minutes", encoding="utf-8")
        raise subprocess.TimeoutExpired(command, 1)

    fetcher = MinutesFetcher(
        tmp_path,
        timeout=1,
        opener=lambda *_args, **_kwargs: Response(b"%PDF-1.4 minutes"),
        runner=timeout_runner,
    )

    with pytest.raises(RuntimeError, match="extraction deadline"):
        fetcher.fetch("https://record.assembly.go.kr/minutes-timeout.pdf")
    assert list((tmp_path / "minutes").glob("*.txt")) == []


def test_python_fallback_timeout_terminates_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing_runner(*_args, **_kwargs):
        raise FileNotFoundError("pdftotext")

    def timeout_process(command, **_kwargs):
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr("kasm.adapters.korea.pdf_text.subprocess.run", timeout_process)
    fetcher = MinutesFetcher(
        tmp_path,
        timeout=1,
        opener=lambda *_args, **_kwargs: Response(b"%PDF-1.4 minutes"),
        runner=missing_runner,
    )

    with pytest.raises(RuntimeError, match="Python PDF extraction exceeded"):
        fetcher.fetch("https://record.assembly.go.kr/python-timeout.pdf")


def test_falls_back_to_python_extraction_when_poppler_is_missing(tmp_path: Path) -> None:
    def missing_runner(*_args, **_kwargs):
        raise FileNotFoundError("pdftotext")

    fetcher = MinutesFetcher(
        tmp_path,
        opener=lambda *_args, **_kwargs: Response(b"%PDF-1.4 minutes"),
        runner=missing_runner,
        fallback_extractor=lambda _path: "위원의 질문과 정부의 답변",
    )

    result = fetcher.fetch("https://record.assembly.go.kr/minutes.pdf")

    assert "정부의 답변" in result.text


def test_rejects_non_official_or_non_pdf_sources(tmp_path: Path) -> None:
    fetcher = MinutesFetcher(tmp_path, opener=lambda *_args, **_kwargs: Response(b"html"))
    with pytest.raises(ValueError):
        fetcher.fetch("https://example.com/minutes.pdf")
    with pytest.raises(RuntimeError, match="not a PDF"):
        fetcher.fetch("https://record.assembly.go.kr/minutes.pdf")


def test_minutes_are_read_with_pdfium_before_poppler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    def pdfium_worker(command, **_kwargs):
        commands.append(command)
        Path(command[-1]).write_text("◯위원장 김영호 개회합니다.", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("Poppler must not run when PDFium succeeds")

    monkeypatch.setattr("kasm.adapters.korea.pdf_text.subprocess.run", pdfium_worker)
    fetcher = MinutesFetcher(
        tmp_path,
        opener=lambda *_args, **_kwargs: Response(b"%PDF-1.4 minutes"),
        runner=unexpected_runner,
    )

    result = fetcher.fetch("https://record.assembly.go.kr/pdfium.pdf")

    assert result.text == "◯위원장 김영호 개회합니다."
    assert "--pdfium-worker" in commands[0]
    # Text cached by an older extractor has another name and is therefore not reused.
    assert result.text_path.name.endswith(".pdfium-1.txt")


def test_a_title_block_stored_after_the_speeches_moves_to_the_front() -> None:
    speeches = "제439회-정무제1차 1\n◯위원장 송기헌 개회합니다.\n"
    title = "제439회국회\n의사일정\n1. 간사 선임의 건"

    assert _title_block_first(speeches + title) == title + "\n" + speeches
    ordinary = "제439회국회\n의사일정\n◯위원장 송기헌 개회합니다."
    assert _title_block_first(ordinary) == ordinary
