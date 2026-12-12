"""Entry program for the make.fun "It Works on My Machine" bounty.

``python3 main.py`` drops one file, ``entry.txt``, into the folder
named by ``MAKEFUN_OUTPUT_DIR`` (``/output`` if the variable is
unset or blank). That file carries a single excuse line and nothing
else: no trailing newline, no second line. A repeat run replaces
it with byte-identical content.

The line is stitched from five short segments, then put through a
gate tougher than the contest's own: the contest only demands 1-200
UTF-8 characters that are not blank, while the gate here also bars
control and format characters, lone surrogates, U+2028/U+2029, and
any whitespace at the edges, so the published file can only hold
one clean line.

The bytes reach their destination through a scratch file made in
the output folder itself (not ``/tmp``: a bind-mounted output
folder may live on another filesystem) and a single rename, so no
reader ever catches a half-written file. Both the scratch file and
the finished file are read back and matched against the expected
bytes, file and folder are flushed to disk, and scratch files from
an interrupted earlier run are cleared away first. The folder
itself is never removed.
"""

from __future__ import annotations

import os
import stat
import tempfile
import time
import unicodedata
from pathlib import Path

# The excuse, held as five segments that join into one fixed line.
# Together they are 154 characters / 156 bytes of UTF-8.
PIECE_SETUP = "On my laptop it's still 3 a.m. in March, "
PIECE_CACHE = "the cache is warm, "
PIECE_SECRET = "the one env var nobody documented is set, "
PIECE_WITNESS = "and the CFO is watching "
PIECE_PUNCH = "\u2014 yours just met production."

DEFAULT_DIR = "/output"
STAGE_PREFIX = ".stage-"
STAGE_SUFFIX = ".tmp"
# A scratch file this old cannot belong to a run that is still
# alive: a live run keeps its scratch file for milliseconds only.
# The age guard also keeps a concurrent run's fresh scratch file
# from being cleared away.
STAGE_MAX_AGE = 60.0

# Unicode general categories barred from the line: Cc for
# controls (tab, newline, C1), Cf for format characters (BOM
# U+FEFF, zero-width marks), Cs for surrogates (unencodable as
# UTF-8), Zl and Zp for the U+2028/U+2029 line and paragraph
# separators.
FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def compose_excuse() -> str:
    """Stitch the five segments into the single published excuse."""
    return (
        PIECE_SETUP
        + PIECE_CACHE
        + PIECE_SECRET
        + PIECE_WITNESS
        + PIECE_PUNCH
    )


def resolve_out_dir() -> Path:
    """Take the output directory from the environment, or the default."""
    raw = os.environ.get("MAKEFUN_OUTPUT_DIR", "")
    chosen = raw.strip() or DEFAULT_DIR
    return Path(chosen)


class ExcuseGate:
    """The strictness gate a candidate line must pass.

    Every check is a small predicate paired with a plain-language
    reason, so a failure says what was wrong instead of returning
    a bare boolean.
    """

    def __init__(self, text: str) -> None:
        self.text = text

    def _size_ok(self) -> bool:
        return 1 <= len(self.text) <= 200

    def _has_content(self) -> bool:
        return bool(self.text.strip())

    def _edges_clean(self) -> bool:
        return self.text == self.text.strip()

    def _chars_clean(self) -> bool:
        for ch in self.text:
            if unicodedata.category(ch) in FORBIDDEN_CATEGORIES:
                return False
            if 0xD800 <= ord(ch) <= 0xDFFF:
                return False
        return True

    def faults(self) -> list[str]:
        """Return every failed check, empty when the line is clean."""
        checks = (
            ("length outside 1..200", self._size_ok),
            ("blank or whitespace-only", self._has_content),
            ("leading or trailing whitespace", self._edges_clean),
            ("forbidden character present", self._chars_clean),
        )
        return [reason for reason, check in checks if not check()]

    def demand_clean(self) -> None:
        """Stop the run when any check fails, naming the failures."""
        found = self.faults()
        if found:
            raise SystemExit("line rejected: " + "; ".join(found))


def check_written_bytes(path: Path, expected: bytes) -> None:
    """Read a file back and insist it matches the expected bytes.

    The bytes must also decode as UTF-8 and clear the line gate,
    so a damaged or cut-off write is caught here, not later.
    """
    actual = path.read_bytes()
    if actual != expected:
        raise SystemExit("read-back mismatch in %s" % path)
    try:
        text = actual.decode("utf-8")
    except UnicodeDecodeError:
        raise SystemExit("read-back is not valid UTF-8 in %s" % path)
    ExcuseGate(text).demand_clean()


def flush_dir(directory: Path) -> None:
    """Flush a directory entry so a rename survives a crash."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class EntryPublisher:
    """Publishes one line atomically as ``entry.txt`` in a folder."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.target = directory / "entry.txt"

    def clear_stale_stages(self) -> int:
        """Drop our own scratch files left by a crashed earlier run.

        Only stages older than STAGE_MAX_AGE are dropped, and any
        error is swallowed: clearing must never block the run.
        """
        now = time.time()
        removed = 0
        try:
            stages = list(
                self.directory.glob(STAGE_PREFIX + "*" + STAGE_SUFFIX)
            )
        except OSError:
            return 0
        for stage in stages:
            try:
                if now - stage.stat().st_mtime < STAGE_MAX_AGE:
                    continue
                stage.unlink()
                removed += 1
            except OSError:
                continue
        return removed

    def _stage_payload(self, payload: bytes) -> Path:
        """Write the payload into a fresh scratch file and verify it."""
        fd, stage_name = tempfile.mkstemp(
            prefix=STAGE_PREFIX, suffix=STAGE_SUFFIX, dir=self.directory
        )
        stage = Path(stage_name)
        try:
            os.chmod(stage, 0o644)
            with os.fdopen(fd, "wb") as handle:
                written = handle.write(payload)
                if written != len(payload):
                    raise SystemExit(
                        "short write: %d of %d bytes"
                        % (written, len(payload))
                    )
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(stage, 0o644)
            check_written_bytes(stage, payload)
        except BaseException:
            if stage.exists():
                stage.unlink()
            raise
        return stage

    def publish(self, payload: bytes) -> None:
        """Stage the payload, rename it over entry.txt, verify it."""
        self.clear_stale_stages()
        stage = self._stage_payload(payload)
        try:
            os.replace(stage, self.target)
            os.chmod(self.target, 0o644)
            flush_dir(self.directory)
        finally:
            if stage.exists():
                stage.unlink()
        check_written_bytes(self.target, payload)
        mode = stat.S_IMODE(self.target.stat().st_mode)
        if mode != 0o644:
            raise SystemExit("output mode is not 0644: %o" % mode)


def main() -> None:
    out_dir = resolve_out_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    line = compose_excuse()
    ExcuseGate(line).demand_clean()

    EntryPublisher(out_dir).publish(line.encode("utf-8"))


if __name__ == "__main__":
    main()
