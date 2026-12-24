from __future__ import annotations

from pathlib import Path

from docx import Document
from pypdf import PdfReader


class ExtractError(ValueError):
    pass


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix == ".docx":
        return _extract_docx(path)
    raise ExtractError("Upload a PDF or DOCX file")


def _extract_pdf(path: Path) -> str:
    try:
        reader = PdfReader(str(path))
        pages = [(page.extract_text() or "") for page in reader.pages]
        text = "\n".join(pages).strip()
    except ExtractError:
        raise
    except Exception as exc:
        raise ExtractError("Could not read the PDF") from exc
    if not text:
        raise ExtractError("Could not extract text from the PDF")
    return text


def _extract_docx(path: Path) -> str:
    try:
        document = Document(str(path))
        paragraphs = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        text = "\n".join(paragraphs).strip()
    except ExtractError:
        raise
    except Exception as exc:
        raise ExtractError("Could not read the DOCX") from exc
    if not text:
        raise ExtractError("Could not extract text from the DOCX")
    return text
