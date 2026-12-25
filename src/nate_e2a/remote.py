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


class RemoteHostError(ValueError):
    """Invalid SSH destination."""


class RemoteSetupError(RuntimeError):
    """The worker could not prepare for synthesis."""


# Each SSH command starts a fresh shell. Keep its PATH first and expand uv's
# user bin directories on the worker, without sourcing interactive shell files.
_WORKER_PATH = (
    'export PATH="${PATH:-/usr/bin:/bin}${UV_TOOL_BIN_DIR:+:$UV_TOOL_BIN_DIR}'
    "${XDG_BIN_HOME:+:$XDG_BIN_HOME}${XDG_DATA_HOME:+:$XDG_DATA_HOME/../bin}"
    ':$HOME/.local/bin"; '
)


def _prepare(ssh: list[str], source: Path) -> str:
    # rsync opens its own SSH session and needs the unmodified PATH.
    # An older worker would read the header aloud before we noticed the missing manifest.
    prepare = (
        "command -v rsync >/dev/null || exit 10; "
        + _WORKER_PATH
        + "command -v nate_e2a >/dev/null || exit 11; "
        "nate_e2a tts --help | grep -q -- --remote || exit 12; "
    )
    if source.suffix.lower() in {".epub", ".azw3", ".mobi", ".djvu"}:
        prepare += "command -v ebook-convert >/dev/null || exit 13; "
    prepare += "mktemp -d /tmp/nate_e2a.XXXXXXXXXXXX"
    try:
        stage = subprocess.check_output(ssh + [prepare], text=True).strip()
    except subprocess.CalledProcessError as exc:
        detail = {
            10: "rsync is missing from the SSH PATH.",
            11: "Cannot find nate_e2a on PATH or in the user bin directories. "
            "Check 'uv tool dir --bin' on the worker.",
            12: "The remote nate_e2a failed to start or does not support --remote.",
            13: "Cannot find ebook-convert. Install Calibre on the worker or "
            "run split-txt locally and send the .txt file.",
            255: "SSH connection failed.",
        }.get(exc.returncode, "Could not create the temporary directory.")
        raise RemoteSetupError(f"Cannot prepare {ssh[-1]}. {detail}") from exc
    if not re.fullmatch(r"/tmp/nate_e2a\.[A-Za-z0-9]{12}", stage):
        raise ValueError("Unexpected remote temporary directory")
    return stage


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
        raise RemoteHostError(
            "Use a host name or user@host. Configure ports in ~/.ssh/config."
        )
    if not source.is_file():
        raise FileNotFoundError(source)
    parent = out_root or source.parent
    parent.mkdir(parents=True, exist_ok=True)
    ssh = ["ssh", "--", host]
    rsync = ["rsync", "-r", "--protect-args", "--"]
    stage = _prepare(ssh, source)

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
        subprocess.run(ssh + [_WORKER_PATH + shlex.join(command)], check=True)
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
