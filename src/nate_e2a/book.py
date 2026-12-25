"""Bibliographic data travels with the text and never controls audio tags or paths."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

import pymupdf
import yaml
from ebooklib.epub import EpubBook
from loguru import logger

_MARKER = "---\n# nate_e2a\n"


@dataclass(frozen=True)
class BookInfo:
    title: str
    author: str
    year: str
    isbn: str
    source_filename: str

    def header(self) -> str:
        fields = yaml.safe_dump(asdict(self), sort_keys=False, allow_unicode=True)
        return _MARKER + fields + "---\n"


def _isbn(values) -> str:
    # Avoid treating unrelated PDF identifiers or an EPUB UUID as an ISBN.
    for value in values:
        for match in re.finditer(
            r"(?<!\d)(?:97[89][ -]?)?(?:\d[ -]?){9}[\dXx](?!\d)", value
        ):
            code = re.sub("[ -]", "", match.group()).upper()
            if len(code) == 13 and code.isdigit():
                if sum(int(d) * (1, 3)[i % 2] for i, d in enumerate(code)) % 10 == 0:
                    return code
            elif len(code) == 10:
                digits = [int(d) for d in code[:-1]]
                digits.append(10 if code[-1] == "X" else int(code[-1]))
                if sum((10 - i) * d for i, d in enumerate(digits)) % 11 == 0:
                    return code
    return ""


def _info(source: Path, title="", author="", date="", identifiers=()) -> BookInfo:
    year = re.match(r"(?:D:)?(\d{4})", date or "")
    return BookInfo(
        title=title or source.stem,
        author=author or "",
        year=year[1] if year else "",
        isbn=_isbn([*identifiers, source.name]),
        source_filename=source.name,
    )


def epub_info(source: Path, book: EpubBook) -> BookInfo:
    def values(name):
        return [v.strip() for v, _ in book.get_metadata("DC", name) if v]

    return _info(
        source,
        title=next(iter(values("title")), ""),
        author="; ".join(values("creator")),
        date=next(iter(values("date")), ""),
        identifiers=values("identifier"),
    )


def pdf_info(source: Path) -> BookInfo:
    try:
        with pymupdf.open(source) as doc:
            metadata = doc.metadata or {}
    except (RuntimeError, ValueError, pymupdf.FileDataError) as err:
        # Metadata is optional. Leave extraction to the existing Poppler reader.
        logger.warning("Could not read PDF metadata for {}: {}", source.name, err)
        return _info(source)
    return _info(
        source,
        title=metadata.get("title"),
        author=metadata.get("author"),
        date=metadata.get("creationDate"),
        identifiers=[metadata.get(k) or "" for k in ("keywords", "subject")],
    )


def read_text(source: Path) -> tuple[BookInfo, str]:
    text = source.read_text(encoding="utf-8", errors="replace")
    start = text.removeprefix("\ufeff")
    if not start.startswith(_MARKER):
        return _info(source), text

    rest = start[len(_MARKER) :]
    end = re.search(r"(?m)^---[ \t]*(?:\n|\Z)", rest)
    if end is None:
        raise ValueError("Missing closing --- in the nate_e2a header")
    try:
        # Scalar strings retain ISBN leading zeros and date-like titles.
        fields = yaml.load(rest[: end.start()], Loader=yaml.BaseLoader)
    except yaml.YAMLError as err:
        raise ValueError(f"Invalid nate_e2a header in {source.name}: {err}") from err
    defaults = asdict(_info(source))
    if not isinstance(fields, dict) or any(
        k not in defaults or not isinstance(v, str) for k, v in fields.items()
    ):
        raise ValueError(
            "Expected simple title, author, year, isbn and source_filename fields"
        )
    return BookInfo(**{**defaults, **fields}), rest[end.end() :]
