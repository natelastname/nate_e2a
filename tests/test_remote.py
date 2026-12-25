import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nate_e2a import cli


def test_remote_rejects_options_and_untrusted_temp_paths(monkeypatch, tmp_path):
    txt = tmp_path / "Book.txt"
    txt.touch()
    with pytest.raises(ValueError, match="host name"):
        cli.tts(str(txt), remote="-oProxyCommand=oops")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "/tmp/not-ours")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("unsafe cleanup")
    )
    with pytest.raises(ValueError, match="temporary directory"):
        cli.tts(str(txt), remote="tts-host")


@pytest.mark.parametrize(
    ("status", "message"),
    [(10, "rsync"), (11, "uv tool dir --bin"), (12, "remote nate_e2a"), (255, "SSH")],
)
def test_worker_setup_stops_before_upload(monkeypatch, tmp_path, status, message):
    src = tmp_path / "Book.txt"
    src.touch()

    def incompatible(argv, text):
        assert "--help" in argv[-1] and "--remote" in argv[-1]
        raise subprocess.CalledProcessError(status, argv)

    monkeypatch.setattr(subprocess, "check_output", incompatible)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("uploaded"))
    with pytest.raises(RuntimeError, match=message):
        cli.tts(str(src), remote="tts-host")


@pytest.mark.parametrize("suffix", [".EPUB", ".azw3", ".mobi", ".djvu"])
def test_cli_missing_calibre_before_upload(tmp_path, monkeypatch, suffix):
    # Run the actual setup command with a worker that only has the uv launcher.
    src = tmp_path / ("Sample" + suffix)
    src.touch()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "grep").symlink_to(shutil.which("grep"))
    (bindir / "rsync").symlink_to("/bin/false")
    ssh = bindir / "ssh"
    ssh.write_text('#!/bin/sh\nexec /bin/sh -c "$3"\n')
    worker = tmp_path / ".local" / "bin" / "nate_e2a"
    worker.parent.mkdir(parents=True)
    worker.write_text("#!/bin/sh\necho --remote\n")
    for path in (ssh, worker):
        path.chmod(0o700)
    for var in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("HOME", str(tmp_path))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from nate_e2a.cli import e2a_cli; e2a_cli()",
            "tts",
            str(src),
            "--remote",
            "user@host",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    message = result.stderr
    assert "user@host" in message and "ebook-convert" in message
    assert "split-txt" in message and "Traceback" not in message


@pytest.mark.parametrize("failure", ["synthesis", "transfer", "missing", "duplicate"])
def test_remote_failure_never_publishes_an_album(tmp_path, monkeypatch, failure):
    src = tmp_path / "Sample.txt"
    src.write_text("Body")
    stage = "/tmp/nate_e2a.XYZ456abc123"
    calls = []

    def run(argv, check):
        calls.append(argv)
        if argv[0] == "ssh" and " tts " in argv[-1]:
            if failure == "synthesis":
                raise subprocess.CalledProcessError(1, argv)
        if argv[0] == "rsync" and argv[-2].endswith("/output/"):
            if failure == "transfer":
                raise subprocess.CalledProcessError(1, argv)
            album = Path(argv[-1]) / "Sample"
            album.mkdir()
            track = dict(number=1, mp3="000001.mp3", lrc="000001.lrc")
            tracks = [track] * (2 if failure == "duplicate" else 1)
            (album / "book.json").write_text(
                json.dumps(
                    dict(schema_version=1, tracks=tracks, track_count=len(tracks))
                )
            )
            (album / "000001.mp3").write_bytes(b"data")
            (album / "00-text.txt").write_text("Book")

    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: stage)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        cli.tts(str(src), remote="tts-host")
    assert calls[-1] == ["ssh", "--", "tts-host", "rm -rf -- " + stage]
    assert list(tmp_path.iterdir()) == [src]


@pytest.mark.skipif(not shutil.which("rsync"), reason="requires rsync")
@pytest.mark.parametrize(
    "location", ["PATH", "home", "UV_TOOL_BIN_DIR", "XDG_BIN_HOME", "XDG_DATA_HOME"]
)
def test_remote_roundtrip(tmp_path, monkeypatch, location):
    """Real rsync client/server, local shell stand-in for SSH, no network or voice."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    ssh = bindir / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--" ]; then shift; fi\n'
        '[ "$1" = "tts-host" ] || exit 9\n'
        "shift\n"
        'exec sh -c "$*"\n'
    )
    # Noninteractive SSH often omits the uv tool directory. Keep the real
    # checkout and local virtual environment off the simulated worker PATH.
    home = tmp_path / "worker home"
    user_bin = home / ".local" / "bin"
    user_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for var in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(var, raising=False)
    if location == "PATH":
        worker = bindir / "nate_e2a"
    elif location == "home":
        worker = user_bin / "nate_e2a"
    else:
        custom = home / "tool prefix" / "bin"
        custom.mkdir(parents=True)
        target = custom.parent / "share" if location == "XDG_DATA_HOME" else custom
        target.mkdir(exist_ok=True)
        monkeypatch.setenv(location, str(target))
        worker = custom / "nate_e2a"
    if worker.parent != user_bin:
        other = user_bin / "nate_e2a"
        other.write_text("#!/bin/sh\nexit 42\n")
        other.chmod(0o700)
    worker.write_text(
        "#!/bin/sh\nexec " + shlex.quote(sys.executable) + " - \"$@\" <<'PY'\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "if '--help' in sys.argv: print('--remote'); sys.exit()\n"
        "assert sys.argv[1] == 'tts' and '--voice=joe' in sys.argv\n"
        "p = Path(sys.argv[2])\n"
        "assert p.read_text() == 'Edited text'\n"
        "out = Path(sys.argv[3].split('=',1)[1]) / 'Book'\n"
        "out.mkdir(parents=True)\n"
        "track = dict(number=1, mp3='000001.mp3', lrc='000001.lrc')\n"
        "(out/'book.json').write_text(json.dumps(dict(schema_version=1, track_count=1, tracks=[track])))\n"
        "(out/'000001.mp3').write_bytes(b'fixture')\n"
        "(out/'000001.lrc').write_text('lyrics')\n"
        "(out/'00-text.txt').write_text(p.name)\n"
        "PY\n"
    )
    for path in (ssh, worker):
        path.chmod(0o700)
    rsync = shutil.which("rsync")
    assert rsync
    (bindir / "rsync").symlink_to(rsync)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.defpath)
    monkeypatch.setenv("RSYNC_RSH", "ssh")
    monkeypatch.setattr(
        cli, "load_piper_voice", lambda _: pytest.fail("loaded locally")
    )
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "O'Brien's $book ; $(touch unexpected).txt"
    src.write_text("Edited text")
    dest = tmp_path / "my books"
    (dest / "Book").mkdir(parents=True)
    out = Path(cli.tts(str(src), outpath=str(dest), voice="joe", remote="tts-host"))
    assert out == dest / "Book-2"
    assert (out / "00-text.txt").read_text() == src.name
    assert not (tmp_path / "unexpected").exists()
