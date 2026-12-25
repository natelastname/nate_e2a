"""Run the regular tts command over SSH and publish a verified local album."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from loguru import logger

from .outpath_generator import _dedupe_path


def _verify(album: Path) -> None:
    index = album / "book.json"
    if not index.is_file():
        raise ValueError("Missing book.json. Check the remote nate_e2a installation.")
    book = json.loads(index.read_text(encoding="utf-8"))
    tracks = book["tracks"]
    if (
        book.get("schema_version") != 1
        or not tracks
        or len(tracks) != book["track_count"]
    ):
        raise ValueError("Invalid or empty remote track list")
    expected = {"book.json", "00-text.txt"}
    for track in tracks:
        for extension in ("mp3", "lrc"):
            name = f"{track['number']:06d}.{extension}"
            if track[extension] != name or name in expected:
                raise ValueError("Unexpected or duplicate remote track")
            expected.add(name)

    files = {
        p.name
        for p in album.iterdir()
        if not p.is_symlink() and p.is_file() and p.stat().st_size
    }
    if files != expected:
        raise ValueError(
            f"Missing, empty or unexpected files: {sorted(files ^ expected)}"
        )


def remote_tts(
    host: str,
    source: Path,
    out_root: Path | None,
    voice: str,
    unspace: bool,
    rm_linearization: bool,
) -> Path:
    if not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w.][\w.-]*", host):
        raise ValueError(
            "Use a host name or user@host. Configure ports in ~/.ssh/config."
        )
    if not source.is_file():
        raise FileNotFoundError(source)
    parent = out_root or source.parent
    parent.mkdir(parents=True, exist_ok=True)
    ssh = ["ssh", "--", host]
    rsync = ["rsync", "-r", "--protect-args", "--"]
    # An older worker would read the header aloud before we noticed the missing manifest.
    prepare = (
        "command -v rsync >/dev/null && "
        "nate_e2a tts --help | grep -q -- --remote && "
        "mktemp -d /tmp/nate_e2a.XXXXXXXXXXXX"
    )
    try:
        stage = subprocess.check_output(ssh + [prepare], text=True).strip()
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"Cannot prepare {host}. Check SSH, rsync and the remote nate_e2a version on PATH."
        ) from exc
    if not re.fullmatch(r"/tmp/nate_e2a\.[A-Za-z0-9]{12}", stage):
        raise ValueError("Unexpected remote temporary directory")

    try:
        logger.info("Uploading {} to {}", source.name, host)
        subprocess.run(rsync + [str(source), f"{host}:{stage}/input/"], check=True)
        command = [
            "env",
            "PYTHONUNBUFFERED=1",
            "nate_e2a",
            "tts",
            f"{stage}/input/{source.name}",
            f"--outpath={stage}/output",
            f"--voice={voice}",
        ]
        if unspace:
            command.append("--unspace")
        if rm_linearization:
            command.append("--rm-linearization")
        # OpenSSH passes one command string to the remote login shell.
        subprocess.run(ssh + [shlex.join(command)], check=True)
        logger.info("Retrieving audio from {}", host)
        with tempfile.TemporaryDirectory(dir=parent, prefix=".nate_e2a-") as local:
            subprocess.run(rsync + [f"{host}:{stage}/output/", local], check=True)
            albums = list(Path(local).iterdir())
            if len(albums) != 1 or not albums[0].is_dir() or albums[0].is_symlink():
                raise ValueError("Expected one remote album directory")
            album = albums[0]
            _verify(album)
            destination = _dedupe_path(parent / album.name)
            album.rename(destination)
            logger.success("Audio written to {}", destination)
            return destination
    finally:
        try:
            subprocess.run(ssh + [f"rm -rf -- {stage}"], check=True)
        except (OSError, subprocess.CalledProcessError):
            logger.warning("Could not remove temporary directory {} on {}", stage, host)
