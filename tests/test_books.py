import json
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pymupdf
import pytest
from ebooklib import epub

from nate_e2a import cli
from nate_e2a.book import BookInfo, pdf_info, read_text
from nate_e2a.types import page_char


def test_split_edit_round_trip(tmp_path):
    source = tmp_path / "Book name.txt"
    source.write_text("First 📄Second", encoding="utf-8")
    cli.split_txt(str(source))
    txt = tmp_path / "BookName.txt"
    info, body = read_text(txt)
    assert info.source_filename == source.name
    assert body == "First📄\n\nSecond📄\n\n"
    edited = replace(info, title="Title: 📄 #1", author="Łucja", isbn="0123456789")
    txt.write_text(edited.header() + body, encoding="utf-8")
    assert read_text(txt) == (edited, body)
    cli.split_txt(str(source))
    assert read_text(txt) == (info, body)


def test_text_compatibility(tmp_path):
    source = tmp_path / "Unedited.txt"
    original = "---\ntitle: This is prose\n---\n📄\nPart two"
    source.write_text(original)
    assert read_text(source)[1] == original
    source.write_bytes(
        b"\xef\xbb\xbf---\r\n# nate_e2a\r\ntitle: Yes\r\nisbn: 000123\r\n---\r\nHello"
    )
    info, body = read_text(source)
    assert (info.title, info.isbn, body) == ("Yes", "000123", "Hello")


@pytest.mark.parametrize(
    "tail", ["title: Book\n", "title: [a,b]\n---\n", "title: [\n---\n"]
)
def test_invalid_marked_header_fails_before_synthesis(tmp_path, tail, monkeypatch):
    source = tmp_path / "Book.txt"
    source.write_text("---\n# nate_e2a\n" + tail)
    monkeypatch.setattr(cli, "load_piper_voice", lambda _: pytest.fail("loaded voice"))
    with pytest.raises(ValueError):
        cli.tts(str(source))
    assert not (tmp_path / "Book").exists()


def test_pdf_metadata(tmp_path):
    src = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.set_metadata(
            dict(
                title="Rome",
                author="A. Writer",
                creationDate="D:20191012",
                keywords="ISBN 978-0-19-280320-7",
            )
        )
        doc.save(src)
    assert pdf_info(src) == BookInfo(
        "Rome", "A. Writer", "2019", "9780192803207", src.name
    )


def test_epub_and_converted_input(tmp_path, monkeypatch):
    from nate_e2a.get_toc import toc_epub

    def write_epub(path):
        book = epub.EpubBook()
        book.set_identifier("urn:isbn:0-306-40615-2")
        book.set_title("Écriture")
        book.add_author("A. Writer")
        book.add_author("B. Writer")
        book.add_metadata("DC", "date", "1998-01-01")
        chapter = epub.EpubHtml(
            title="Heading", file_name="ch.xhtml", content="<p>Page</p>"
        )
        book.add_item(chapter)
        book.add_item(epub.EpubNcx())
        book.toc = [chapter]
        book.spine = [chapter]
        epub.write_epub(str(path), book)

    monkeypatch.setattr(toc_epub, "html_str_to_text", lambda _: "Page")
    monkeypatch.setattr(toc_epub, "preprocess_text", lambda t, _: t)
    monkeypatch.setattr(cli, "run", lambda cmd: write_epub(cmd[-1]))
    for suffix in ["epub", "mobi"]:
        src = tmp_path / f"Title.{suffix}"
        if suffix == "epub":
            write_epub(src)
        else:
            src.touch()
        cli.split_txt(str(src))
        info, body = read_text(tmp_path / "Title.txt")
        assert info == BookInfo(
            "Écriture", "A. Writer; B. Writer", "1998", "0306406152", src.name
        )
        assert body == "Page📄\n\n"


@pytest.mark.skipif(
    not all(map(shutil.which, ("ffmpeg", "id3v2"))), reason="requires audio tools"
)
def test_synthesis_writes_manifest_without_changing_tags(tmp_path, monkeypatch):
    from mutagen.mp3 import MP3

    spoken = []

    class SilentVoice:
        def synthesize(self, sentence, wav):
            spoken.append(sentence)
            wav.writeframes(b"\0\0" * 11025)

    monkeypatch.setattr(cli, "load_piper_voice", lambda _: SilentVoice())
    text = tmp_path / "My edited file.txt"
    info = BookInfo(
        "Other title", "Other author", "1990", "0306406152", "ORIGINAL.epub"
    )
    body = page_char.join(["First.", "  ", "Second."])
    conversions = set()
    for header in [info.header(), ""]:
        text.write_text(header + body)
        out = Path(cli.tts(str(text), voice="joe"))
        data = json.loads((out / "book.json").read_text())
        assert data["source_filename"] == (
            info.source_filename if header else text.name
        )
        assert data["title"] == (info.title if header else text.stem)
        assert data["author"] == (info.author if header else "")
        conversions.add(UUID(data["conversion_id"]))
        assert datetime.fromisoformat(data["synthesized_at"]).tzinfo
        assert data["voice"] == "joe"
        assert data["track_count"] == 2
        assert [t["number"] for t in data["tracks"]] == [1, 3]
        assert data["duration_ms"] == sum(t["duration_ms"] for t in data["tracks"]) > 0
        assert (out / "00-text.txt").read_text() == "First.📄\nSecond.📄\n"
        for track in data["tracks"]:
            n = track["number"]
            mp3 = MP3(out / track["mp3"])
            assert str(mp3["TALB"]) == str(mp3["TPE1"]) == "MyEditedFile"
            assert str(mp3["TIT2"]) == track["title"] == f"{n:06d} p. {n}"
            assert mp3.tags.getall("SYLT")
            assert "Other" not in (out / track["lrc"]).read_text()
    assert len(conversions) == 2
    assert spoken == ["First.", "Second."] * 2
