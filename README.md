# nate_e2a

`nate_e2a` is a command-line ebook-to-audio pipeline. It extracts readable text from ebooks, splits the book into tracks, synthesizes speech with Piper, and writes a directory of MP3 files with synchronized text.

The default voice is Piper's `en_GB-alan-medium`. Model files are downloaded automatically on first use and cached locally.

## Features

- Converts PDF, EPUB, TXT, AZW3, MOBI, and DJVU input
- Uses ebook structure / table-of-contents information to split books into tracks
- Synthesizes speech with Piper locally or on an SSH host
- Encodes 64 kbps MP3 files
- Writes ID3 metadata and embedded synchronized lyrics (SYLT)
- Writes matching `.lrc` lyric files for each track
- Preserves the extracted book text as `00-text.txt`
- Carries editable bibliographic metadata from `split-txt` into `book.json`

## Requirements

`nate_e2a` currently requires Python 3.10.

The Python environment is managed with [uv](https://docs.astral.sh/uv/). The TTS pipeline also invokes a few system executables:

- `ffmpeg` — required to encode MP3 files
- `id3v2` — required to write track metadata
- `ebook-convert` from Calibre — required for EPUB, AZW3, MOBI, and DJVU input
- `qpdf` — only required when using `--rm-linearization` with a PDF

## Installation

Clone the repository and install the locked environment:

```bash
git clone https://github.com/natelastname/nate_e2a.git
cd nate_e2a
uv sync
```

Check the CLI:

```bash
uv run nate_e2a --help
```

## Usage

Convert an ebook to audio:

```bash
uv run nate_e2a tts book.epub
```

By default, output is written alongside the input file in a directory derived from the book's filename. To choose an output parent directory:

```bash
uv run nate_e2a tts book.pdf --outpath ~/Audiobooks
```

The first TTS run downloads the `en_GB-alan-medium` Piper model and its configuration into the platform-specific `nate_e2a` user cache.

### Extract text without TTS

`split-txt` runs the ebook parsing / splitting stage without synthesizing audio:

```bash
uv run nate_e2a split-txt book.epub
```

### Edit the text before synthesis

`split-txt` puts a short YAML header at the top of the UTF-8 file. For example, after running `nate_e2a split-txt Book.epub`, open `Book.txt` in your editor.

```yaml
---
# nate_e2a
title: The Roman Revolution
author: Ronald Syme
year: '1939'
isbn: '9780192803207'
source_filename: Book.epub
---
```

Leave the marker and closing line in place. You can edit the values or ignore the header. Quote values containing a colon followed by a space or a literal comment. EPUB metadata comes from the book's Dublin Core fields. A PDF's creation year is only a hint and may differ from its publication year. Missing titles fall back to the original filename stem. Checksum-valid ISBNs can also come from the filename.

The header stays out of speech, lyrics and `00-text.txt`. Existing plain text still works, including ordinary text with `---` separators. The edited input filename still determines the output directory, artist and album. The 📄 separators still control the numbered tracks. Repeating `split-txt` can overwrite the same text file.

### Synthesize on another machine

Install a version with `--remote` on both machines. Both need rsync with support for `--protect-args`, and the worker needs `ffmpeg` and `id3v2`. Use an SSH alias or `user@hostname`. Configure any custom port in `~/.ssh/config`.

```bash
nate_e2a tts Book.txt --remote user@tts-host --outpath ~/Audiobooks
```

An editable `uv tool install --editable .` works even when a non-interactive SSH session omits `~/.local/bin`. The client checks the worker's existing `PATH` first, then user bin directories including `~/.local/bin`. Custom uv and XDG settings need to be visible to the SSH session. To check a default uv install, run `ssh user@tts-host '"$HOME/.local/bin/nate_e2a" tts --help'` and look for `--remote`.

For EPUB, AZW3, MOBI and DJVU files, the worker needs Calibre's `ebook-convert`. If only your local machine has Calibre, run `nate_e2a split-txt Book.epub` locally, edit the resulting text if desired, then send `Book.txt` as above. Text input requires no Calibre on the worker.

The command copies the input into a private temporary directory, streams progress, downloads the album and checks the track list and files before publishing it locally. The usual `--outpath` selects a **local** output parent. For example, add `--voice joe --outpath ~/Audiobooks` to choose a voice and destination. The worker needs enough space in `/tmp` for the input and output. It keeps its voice cache. The command attempts to remove staging files on success and failure.

Omit `--remote` to run locally.

For command-specific options:

```bash
uv run nate_e2a tts --help
uv run nate_e2a split-txt --help
```

### PDF linearization workaround

Some PDFs can be normalized through `qpdf` before parsing:

```bash
uv run nate_e2a tts book.pdf --rm-linearization
```

## Output

A normal TTS run produces one numbered MP3 per extracted track, a matching LRC file, and a copy of the processed text:

```text
BookName/
├── 000001.mp3
├── 000001.lrc
├── 000002.mp3
├── 000002.lrc
├── ...
├── 00-text.txt
└── book.json
```

The MP3 files also contain ID3 metadata and embedded sentence-level synchronized lyrics.

`book.json` records the five header fields, schema version, unique conversion ID, UTC synthesis timestamp, voice, track count and total duration in milliseconds. Each track records its actual number, title, relative MP3 and LRC filenames, and duration in milliseconds. Empty pages may cause gaps in the numbering. The conversion ID identifies a single run, so making another copy of the same book produces a new ID.

## Development

Install the development dependencies and run the test suite with uv:

```bash
uv sync
uv run pytest
```

## License

MIT. See [LICENSE](LICENSE).
