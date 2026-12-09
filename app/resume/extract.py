"""Text extraction from resume files (PDF, DOCX).

Files are processed in memory and never written to disk. DOCX files are read as
plain XML through python-docx, so macros are never executed; macro-enabled files
are rejected outright.
"""

import io
import re
import zipfile
from enum import StrEnum

import pdfplumber
from docx import Document

MAX_PDF_PAGES = 30
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 1000
MAX_CONTENT_TYPES_BYTES = 256 * 1024
MIN_TEXT_CHARS = 100
MAX_TEXT_CHARS = 30_000


class ResumeKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TEXT = "text"
    FORM = "form"


class ResumeErrorCode(StrEnum):
    TOO_LARGE = "too_large"
    UNSUPPORTED = "unsupported"
    BROKEN = "broken"
    TOO_SHORT = "too_short"
    TOO_COMPLEX = "too_complex"


class ResumeError(Exception):
    """Resume cannot be accepted; code maps to a user-facing text in the bot."""

    def __init__(self, code: ResumeErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


def detect_kind(data: bytes) -> ResumeKind:
    """Detect the file type by content, not by name or declared MIME type."""
    if data.startswith(b"%PDF-"):
        return ResumeKind.PDF
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                # Check declared sizes before decompressing anything (zip bombs).
                _check_zip_limits(archive)
                names = set(archive.namelist())
                content_types = b""
                if "[Content_Types].xml" in names:
                    # Declared sizes can lie: never read more than a small prefix.
                    with archive.open("[Content_Types].xml") as stream:
                        content_types = stream.read(MAX_CONTENT_TYPES_BYTES)
        except zipfile.BadZipFile as exc:
            raise ResumeError(ResumeErrorCode.BROKEN) from exc
        macro = "word/vbaProject.bin" in names or b"macroEnabled" in content_types
        if "word/document.xml" in names and not macro:
            return ResumeKind.DOCX
    raise ResumeError(ResumeErrorCode.UNSUPPORTED)


def _check_zip_limits(archive: zipfile.ZipFile) -> None:
    infos = archive.infolist()
    total = sum(info.file_size for info in infos)
    if len(infos) > MAX_DOCX_ENTRIES or total > MAX_DOCX_UNCOMPRESSED_BYTES:
        raise ResumeError(ResumeErrorCode.TOO_LARGE)


def normalize_text(text: str) -> str:
    """Collapse runs of spaces and blank lines, drop control characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:MAX_TEXT_CHARS]


def _extract_pdf(data: bytes) -> str:
    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:MAX_PDF_PAGES]:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def _extract_docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        _check_zip_limits(archive)
    document = Document(io.BytesIO(data))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            parts.append(" | ".join(cell for cell in cells if cell))
    return "\n".join(parts)


def extract_file_text(data: bytes, max_bytes: int) -> tuple[ResumeKind, str]:
    """Return the detected kind and normalized text of a resume file."""
    if len(data) > max_bytes:
        raise ResumeError(ResumeErrorCode.TOO_LARGE)
    kind = detect_kind(data)
    try:
        raw = _extract_pdf(data) if kind is ResumeKind.PDF else _extract_docx(data)
    except ResumeError:
        raise
    except Exception as exc:  # parser libraries raise many unrelated exception types
        raise ResumeError(ResumeErrorCode.BROKEN) from exc
    return kind, check_text(raw)


def check_text(raw: str) -> str:
    """Normalize resume text and make sure there is enough of it."""
    text = normalize_text(raw)
    if len(text) < MIN_TEXT_CHARS:
        raise ResumeError(ResumeErrorCode.TOO_SHORT)
    return text
