# -*- coding: utf-8 -*-
"""
Created on 2024-12-08T10:04:25-05:00

@author: nate
"""
import atexit
import dataclasses
import shlex
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Optional

import argh
from ebooklib import epub
from loguru import logger

from .book import BookInfo, epub_info, pdf_info, read_text
from .get_model import DEFAULT_VOICE, load_piper_voice
from .get_toc import get_toc_epub, get_toc_pdf, get_toc_txt
from .outpath_generator import gen_outpath
from .pipeline import convert_text
from .remote import RemoteHostError, RemoteSetupError, remote_tts
from .types import RunArgs, RunMode, TOCStrat, page_char

# --------------------------- subprocess utils ---------------------------

def run(cmd: list[str]) -> None:
    """Run a subprocess command with check=True, no shell."""
    logger.debug("Running: {}", " ".join(shlex.quote(c) for c in cmd))
    subprocess.run(cmd, check=True)

# --------------------------- pdf linearization --------------------------

def strip_linearization_to_temp(input_pdf: Path) -> Path:
    """
    Use qpdf to strip linearization and normalize content to a temp PDF file.
    File is removed on process exit.
    """
    input_pdf = input_pdf.resolve()
    _, out_path_str = tempfile.mkstemp(suffix=".pdf", prefix="e2a.qpdf.")
    Path(out_path_str).unlink(missing_ok=True)  # qpdf will create it

    out_path = Path(out_path_str)

    def _cleanup() -> None:
        out_path.unlink(missing_ok=True)

    atexit.register(_cleanup)

    run([
        "qpdf",
        str(input_pdf),
        "--qdf",
        "--normalize-content=y",
        str(out_path),
    ])
    return out_path


def _coerce_suffix(p: Path) -> str:
    return p.suffix.lower().lstrip(".")

def _maybe_strip_pdf(args: RunArgs) -> RunArgs:
    p = Path(args.infile)
    if args.rm_linearization and _coerce_suffix(p) == "pdf":
        logger.info("Stripping PDF linearization…")
        stripped = strip_linearization_to_temp(p)
        logger.info("Linearization stripped to temp: {}", stripped)
        return dataclasses.replace(args, infile=str(stripped))
    return args

# --------------------------- generator selection ------------------------

@contextmanager
def open_book(args: RunArgs, source: Path):
    """Keep temporary conversions alive while consuming the original track iterator."""
    infile = Path(args.infile)
    suffix = _coerce_suffix(infile)
    if suffix == "txt":
        info, body = read_text(infile)
        yield info, get_toc_txt(body)
    elif suffix == "pdf":
        yield pdf_info(source), get_toc_pdf(args)
    elif suffix == "epub":
        book = epub.read_epub(str(infile), options={"ignore_ncx": True})
        yield epub_info(source, book), get_toc_epub(args, book)
    elif suffix in {"azw3", "mobi", "djvu"}:
        with tempfile.TemporaryDirectory(prefix="e2a.") as tempdir:
            converted = Path(tempdir) / f"{infile.stem}.epub"
            run(["ebook-convert", str(infile), str(converted)])
            with open_book(dataclasses.replace(args, infile=str(converted)), source) as result:
                yield result
    else:
        raise ValueError(f"No chunk generator for '*.{suffix}' files.")


# --------------------------- outpath helpers ----------------------------

def ensure_outdir(base_outpath: Optional[Path], infile: Path) -> tuple[str, Path]:
    """
    Compute album name and ensure the final outpath directory exists.
    """
    out_root = (base_outpath or infile.parent).resolve()
    album, outdir = gen_outpath(str(out_root), str(infile))
    outdir_path = Path(outdir)
    outdir_path.mkdir(parents=True, exist_ok=True)
    return album, outdir_path

def plain_outfile(base_outpath: Optional[Path], infile: Path) -> Path:
    """
    Where split_txt writes by default: a sibling .txt under outpath root.
    (Not in the input directory.)
    """
    out_root = (base_outpath or infile.parent).resolve()
    album, outdir = gen_outpath(str(out_root), str(infile))
    outdir_path = Path(outdir+".txt")
    return outdir_path

# --------------------------- core operations ----------------------------

def write_toc_text(outfile: Path, toc: Iterable, info: BookInfo) -> None:
    """
    Stream TOC chunks to disk with page separators, avoiding big in-memory strings.
    """
    outfile.parent.mkdir(parents=True, exist_ok=True)

    with outfile.open("w", encoding="utf-8") as fp:
        fp.write(info.header())
        for i, toc_item in enumerate(toc):
            logger.info("{:4}: {}", i, getattr(toc_item, "title", str(toc_item)))
            page_txt = (getattr(toc_item, "text", "") or "").strip()
            fp.write(page_txt)
            fp.write(page_char + "\n\n")


# --------------------------- CLI commands --------------------------------

def split_txt(
    infile: str,
    toc_strat: TOCStrat = TOCStrat.DEFAULT,
    unspace: bool = False,
    rm_linearization: bool = False,
) -> None:
    """
    Extract TOC text into a single .txt with page separators.
    """
    src = Path(infile).resolve()
    inf = Path(infile)
    if not inf.is_file():
        raise Exception('Not a file')

    out_root = inf.parent

    runargs = RunArgs(
        infile=str(src),
        outpath=str(out_root or src.parent),
        toc_strat=toc_strat,
        unspace=unspace,
        run_mode="full",
        rm_linearization=rm_linearization,
    )

    runargs = _maybe_strip_pdf(runargs)

    outfile = plain_outfile(out_root, Path(runargs.infile))

    logger.info("Writing text to {}", outfile)
    with open_book(runargs, src) as (info, tracks):
        write_toc_text(outfile, tracks, info)
    logger.success("Done: {}", outfile)



@argh.arg("-r", "--rm-linearization")
@argh.arg("--remote", help="Synthesize over SSH on HOST and download the album")
@argh.wrap_errors([RemoteHostError, RemoteSetupError], processor=str)
def tts(
    infile: str,
    *,
    outpath: Optional[str] = None,
    voice: str = DEFAULT_VOICE,
    remote: Optional[str] = None,
    toc_strat: TOCStrat = TOCStrat.DEFAULT,
    unspace: bool = False,
    run_mode: RunMode = RunMode.NORMAL,
    rm_linearization: bool = False,
) -> Optional[str]:
    """
    TTS pipeline.
    """
    src = Path(infile).resolve()
    out_root = Path(outpath).resolve() if outpath else None

    runargs = RunArgs(
        infile=str(src),
        outpath=str(out_root or src.parent),
        toc_strat=toc_strat,
        unspace=unspace,
        run_mode=run_mode,
        rm_linearization=rm_linearization,
    )

    if remote is not None:
        if run_mode != RunMode.NORMAL:
            raise ValueError("--remote is only available for synthesis")
        return str(remote_tts(remote, src, out_root, voice, unspace, rm_linearization))

    runargs = _maybe_strip_pdf(runargs)
    with open_book(runargs, src) as (info, tracks):
        if runargs.run_mode != RunMode.NORMAL:
            for i, toc_item in enumerate(tracks):
                if runargs.run_mode == "name":
                    print(f"{i:4}: {toc_item}")
                    continue
                if runargs.run_mode == "full":
                    print("#####################################################")
                    print(f"{i:4}: {toc_item.title}")
                    print("#####################################################")
                    print((toc_item.text or "").strip())
                    print("#####################################################")
            return None

        album, final_outdir = ensure_outdir(out_root, Path(runargs.infile))
        piper_voice = load_piper_voice(voice)
        convert_text(
            tracks,
            str(final_outdir),
            album,
            piper_voice,
            book=info,
            voice_name=voice,
            bitrate_kbps=64,
        )

    logger.success("Audio written to {}", final_outdir)
    return str(final_outdir)


def e2a_cli() -> None:
    parser = argh.ArghParser()
    parser.add_commands([split_txt, tts])
    parser.dispatch()
