# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Reading PDF statements into page text."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterable
from typing import Any, Protocol

import pdfplumber

from ingestion.pdf_page import PdfPage


class PdfDocument(Protocol):
    pages: Iterable[PdfPage]

    def __enter__(self) -> PdfDocument: ...

    def __exit__(self, *args: object) -> bool | None: ...


PdfOpener = Callable[[io.BytesIO], PdfDocument]


def open_pdf(source: io.BytesIO) -> Any:
    # pdfplumber's document type is structurally a PdfDocument but not declared as one.
    return pdfplumber.open(source)


def pdf_page_texts(pdf_opener: PdfOpener, content: bytes) -> list[str]:
    with pdf_opener(io.BytesIO(content)) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


def read_pdf_page_texts(
    content: bytes, *, error_message: str = "Could not read the statement PDF"
) -> list[str]:
    """Normalize PDF library failures across supported pdfplumber versions."""
    try:
        return pdf_page_texts(open_pdf, content)
    except Exception as error:
        raise ValueError(error_message) from error
