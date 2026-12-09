"""Resume text extraction and contact removal."""

import io
import zipfile

import pytest
from docx import Document

from app.resume.contacts import PLACEHOLDER, strip_contacts
from app.resume.extract import (
    ResumeError,
    ResumeErrorCode,
    ResumeKind,
    check_text,
    detect_kind,
    extract_file_text,
    normalize_text,
)

MAX = 10 * 1024 * 1024
BODY = "Python developer with 5 years of experience in backend services. " * 4


def make_pdf(text: str) -> bytes:
    """Build a minimal single-page PDF with ASCII text in Helvetica."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return out.getvalue()


def make_docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                grid.cell(r, c).text = value
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_pdf_text_is_extracted() -> None:
    kind, text = extract_file_text(make_pdf(BODY), MAX)
    assert kind is ResumeKind.PDF
    assert "Python developer" in text


def test_docx_text_and_tables_are_extracted() -> None:
    data = make_docx(["Аналитик данных", BODY], table=[["Навыки", "SQL, Python"]])
    kind, text = extract_file_text(data, MAX)
    assert kind is ResumeKind.DOCX
    assert "Аналитик данных" in text
    assert "Навыки | SQL, Python" in text


def test_file_over_limit_is_rejected() -> None:
    with pytest.raises(ResumeError) as error:
        extract_file_text(make_pdf(BODY), max_bytes=100)
    assert error.value.code is ResumeErrorCode.TOO_LARGE


@pytest.mark.parametrize("data", [b"just text", b"\xd0\xcf\x11\xe0 old doc", b"MZ\x90\x00exe"])
def test_unsupported_formats_are_rejected(data: bytes) -> None:
    with pytest.raises(ResumeError) as error:
        detect_kind(data)
    assert error.value.code is ResumeErrorCode.UNSUPPORTED


def test_macro_enabled_docx_is_rejected() -> None:
    source = zipfile.ZipFile(io.BytesIO(make_docx([BODY])))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr("word/vbaProject.bin", b"macro")
    with pytest.raises(ResumeError) as error:
        detect_kind(out.getvalue())
    assert error.value.code is ResumeErrorCode.UNSUPPORTED


def test_plain_zip_is_rejected() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("readme.txt", "hello")
    with pytest.raises(ResumeError):
        detect_kind(out.getvalue())


def test_broken_pdf_is_reported() -> None:
    with pytest.raises(ResumeError) as error:
        extract_file_text(b"%PDF-1.4 garbage", MAX)
    assert error.value.code is ResumeErrorCode.BROKEN


def test_short_text_is_rejected() -> None:
    with pytest.raises(ResumeError) as error:
        check_text("Ищу работу")
    assert error.value.code is ResumeErrorCode.TOO_SHORT


def test_normalize_collapses_whitespace() -> None:
    assert normalize_text("a \t b\r\n\n\n\nc\x00") == "a b\n\nc"


@pytest.mark.parametrize(
    "contact",
    [
        "+7 (999) 123-45-67",
        "8 999 123 45 67",
        "89991234567",
        "+375 29 123-45-67",
        "ivan.petrov@mail.ru",
        "https://linkedin.com/in/ivan",
        "t.me/ivan_petrov",
        "github.com/ivanpetrov",
        "@ivan_petrov",
    ],
)
def test_contacts_are_removed(contact: str) -> None:
    cleaned = strip_contacts(f"Опыт работы 5 лет. Связь: {contact} в любое время")
    assert contact not in cleaned
    assert PLACEHOLDER in cleaned
    assert "Опыт работы 5 лет" in cleaned


@pytest.mark.parametrize(
    "line",
    [
        "Телефон: 8-999-1234567",
        "Адрес: Москва, ул. Ленина, д. 5, кв. 10",
        "Telegram - ivanpetrov",
        "ФИО: Петров Иван Сергеевич",
        "Дата рождения: 01.02.1990",
    ],
)
def test_labelled_contact_lines_are_removed(line: str) -> None:
    value = line.split(":", 1)[-1].split("-", 1)[-1].strip()
    cleaned = strip_contacts(f"Резюме\n{line}\nНавыки: Python")
    assert value not in cleaned
    assert "Навыки: Python" in cleaned


def test_street_address_is_removed() -> None:
    cleaned = strip_contacts("Живу: Казань, ул. Баумана, д. 12, кв. 3\nОпыт 3 года")
    assert "Баумана" not in cleaned


@pytest.mark.parametrize(
    "name", ["Петров Иван Сергеевич", "Анна Смирнова", "Иванова Мария Петровна"]
)
def test_header_name_is_removed(name: str) -> None:
    cleaned = strip_contacts(f"{name}\nМенеджер проектов\nОпыт 7 лет")
    assert name not in cleaned
    assert "Менеджер проектов" in cleaned


@pytest.mark.parametrize(
    "text",
    [
        "Senior Python Developer",
        "Зарплата от 150 000 до 200 000 руб.",
        "Опыт: 2019 - 2023, 2023 - н.в.",
        "Менеджер проектов",
        "Город: Москва",
        "Python, SQL, Docker, Kubernetes",
    ],
)
def test_useful_text_is_kept(text: str) -> None:
    assert strip_contacts(text) == text


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("Иванов Иван Иванович, 35 лет", "Иванов"),
        ("Python Developer — Ivan Petrov", "Ivan Petrov"),
        ("Ivan Petrov | Data Analyst", "Ivan Petrov"),
    ],
)
def test_name_inside_header_line_is_removed(line: str, name: str) -> None:
    cleaned = strip_contacts(f"{line}\nОпыт 5 лет")
    assert name not in cleaned
    assert "Опыт 5 лет" in cleaned


@pytest.mark.parametrize(
    "header",
    ["Senior Python Developer", "JUNIOR DATA ANALYST", "Product Designer", "Главный Бухгалтер"],
)
def test_job_titles_in_header_are_kept(header: str) -> None:
    assert header in strip_contacts(f"{header}\nОпыт 5 лет")


@pytest.mark.parametrize(
    "text",
    [
        "Москва, ул. Ленина 5, кв 3",
        "пр-т Мира, 12",
        "Казань, мкр Азино 7",
        "ivan(at)mail.ru",
        "ivan [собака] yandex [точка] ru",
    ],
)
def test_more_contact_forms_are_removed(text: str) -> None:
    cleaned = strip_contacts(f"Связь: {text}")
    for token in ("Ленина", "Мира", "Азино", "ivan"):
        assert token not in cleaned


def test_zip_bomb_is_rejected_before_decompression() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", "<w/>")
        archive.writestr("[Content_Types].xml", b"0" * (60 * 1024 * 1024))
    with pytest.raises(ResumeError) as error:
        detect_kind(out.getvalue())
    assert error.value.code is ResumeErrorCode.TOO_LARGE
