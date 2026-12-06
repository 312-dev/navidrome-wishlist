"""Knowing which wanted songs are already files in the music directory.

A want list is fed by things heard and things loved, and plenty of those are
songs already bought somewhere else and filed by hand. Offering one of those
for sale again is noise, and putting it in a basket is a double purchase
waiting to happen, so a wanted track that matches a file on disk is marked
`owned` and leaves the queue.

The files are asked, not their names. A library collected over years is named
three different ways, while the tags were written by whoever sold the file.
FLAC is read here, since that is what a lossless shop delivers; MP4 goes
through `tags.read`.

"The same song" is looser here than it is for a download. `match.score`
refuses "California Dreamin' (Single Version)" for a want that says only
"California Dreamin'", which is right when choosing what to file and wrong
when asking whether to buy it again. A file whose only difference is a note
that it is a remaster, the single or the album version counts as owning the
song. A live cut, a demo or a remix does not.
"""

from __future__ import annotations

import os
import re
import struct
import threading
import time
from pathlib import Path
from typing import Any

from . import identity, match, tags
from .db import transaction
from .log import get

log = get("library")

KIND = "library"

# How long an index is trusted before the directory is walked again.
FRESH_FOR_SECONDS = 30

# A version note that leaves a studio recording the song its owner would say
# they have, as `identity.parse_title` folds it.
_SAME_SONG = re.compile(
    r"^((\d{4} )?remaster(ed)?( version)?( \d{4})?|single version|album version)$")

_VORBIS_COMMENT = 4
_walking = threading.Lock()
_walked_at = 0.0


def flac_tags(path: Path | str) -> tuple[str, str] | None:
    """The artist and title a FLAC file's own comment block gives, if both.

    Only the metadata blocks at the head of the file are touched: each states
    its length, so the pictures and seek tables ahead of the comments are
    stepped over without being read.
    """
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"fLaC":
                return None
            while True:
                header = f.read(4)
                if len(header) < 4:
                    return None
                length = int.from_bytes(header[1:], "big")
                if header[0] & 0x7F != _VORBIS_COMMENT:
                    if header[0] & 0x80:
                        return None
                    f.seek(length, os.SEEK_CUR)
                    continue
                return _artist_and_title(f.read(length))
    except (OSError, struct.error, ValueError):
        return None


def _artist_and_title(block: bytes) -> tuple[str, str] | None:
    (vendor,) = struct.unpack_from("<I", block, 0)
    at = 4 + vendor
    (count,) = struct.unpack_from("<I", block, at)
    at += 4
    found: dict[str, str] = {}
    for _ in range(count):
        (size,) = struct.unpack_from("<I", block, at)
        key, _, value = block[at + 4:at + 4 + size].decode("utf-8", "replace").partition("=")
        at += 4 + size
        found.setdefault(key.upper(), value)
    artist, title = found.get("ARTIST", "").strip(), found.get("TITLE", "").strip()
    return (artist, title) if artist and title else None


def _read(path: Path) -> tuple[str, str] | None:
    if path.suffix.lower() == ".flac":
        return flac_tags(path)
    read = tags.read(path)
    return (read.artist, read.title) if read.artist and read.title else None


def refresh(svc: Any, *, force: bool = False) -> int:
    """Bring the index level with the music directory; return files read.

    A file is opened only when it is new or its size or modified time moved,
    so a pass over a library that has not changed costs one directory walk.
    """
    global _walked_at
    with _walking:
        if not force and time.time() - _walked_at < FRESH_FOR_SECONDS:
            return 0
        root = Path(svc.settings.music_dir)
        staging = Path(svc.settings.staging_dir)
        conn = svc.db()
        try:
            known = {r[0]: (r[1], r[2]) for r in
                     conn.execute("SELECT path, size, mtime FROM library_files")}
            seen: set[str] = set()
            changed: list[tuple] = []
            for folder, _, names in os.walk(root):
                if Path(folder) == staging:
                    continue
                for name in names:
                    if not name.lower().endswith((".flac", ".m4a")):
                        continue
                    path = os.path.join(folder, name)
                    try:
                        stat = os.stat(path)
                    except OSError:
                        continue
                    seen.add(path)
                    if known.get(path) == (stat.st_size, int(stat.st_mtime)):
                        continue
                    artist, title = _read(Path(path)) or (None, None)
                    key = identity.parse_title(title).base if title else None
                    changed.append((path, stat.st_size, int(stat.st_mtime), artist, title, key))
            gone = [(p,) for p in known if p not in seen]
            with transaction(conn):
                conn.executemany("INSERT OR REPLACE INTO library_files"
                                 "(path, size, mtime, artist, title, title_key)"
                                 " VALUES(?,?,?,?,?,?)", changed)
                conn.executemany("DELETE FROM library_files WHERE path=?", gone)
        finally:
            conn.close()
        _walked_at = time.time()
        if changed or gone:
            log.info("library indexed", context={
                "read": len(changed), "gone": len(gone), "files": len(seen)})
        return len(changed)


def owned_file(svc: Any, artist: str, title: str) -> str | None:
    """The path of a file that is this song, or None. Reads the index as it is."""
    wanted = identity.build_identity(artist, title)
    conn = svc.db()
    try:
        files = conn.execute("SELECT path, artist, title FROM library_files WHERE title_key=?",
                             (wanted.title.base,)).fetchall()
    finally:
        conn.close()
    for path, file_artist, file_title in files:
        decision = match.score(wanted, identity.build_identity(file_artist, file_title))
        if decision.outcome != "refused":
            return path
        if decision.gate_failed == "VERSION_MISMATCH" and not wanted.title.version:
            version = identity.parse_title(file_title).version
            if version and all(_SAME_SONG.match(v) for v in version):
                return path
    return None


def settle(svc: Any, track: dict) -> str | None:
    """Mark one queued track owned if the library holds it; return the file."""
    if track["status"] != "queued":
        return None
    path = owned_file(svc, track["artist"], track["title"])
    if path:
        svc.tracks.set_status(track["id"], "owned")
        svc.bus.publish("track.updated", id=track["id"], status="owned")
        log.info("already in the library", context={"track": track["id"], "file": path})
    return path


def reconcile(svc: Any, track_id: int | None = None) -> int:
    """Check one queued track, or all of them, against the files; return how many left."""
    refresh(svc)
    if track_id is not None:
        track = svc.tracks.get(track_id)
        return int(bool(track and settle(svc, track)))
    return sum(1 for track in svc.tracks.queued() if settle(svc, track))


def register(svc: Any) -> None:
    """Wire the check into the job queue: a job with a track checks that one."""
    svc.jobs.register(KIND, lambda job, progress: reconcile(svc, job.track_id))
