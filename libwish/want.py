"""A song somebody asked for by name, from outside the sources this polls.

Last.fm and ListenBrainz are read on a timer. This is the other direction: a
client says "this song" and it goes on the want list at once. The first such
client is a phone app that forwards what Google's Song Search recognised, and
what it has to offer is one undivided string, `Fleetwood Mac You Make Loving
Fun`, with nothing marking where the artist ends.

Splitting that string is not guessed at. Deezer is asked for it as a plain
query and a result is believed only if its own artist and title, folded and
joined, are exactly the string that was asked for, in either order, or its
title is one end of the string and the rest is an artist it credits. Deezer's
ranking is not evidence here any more than it is in `enrich`: the first hit for
a song is routinely a cover or a tie-in. A string no result reproduces is
refused, and the caller is told so, since a row filed under the wrong artist
would then sit on the list matching nothing in any shop.

A caller that already knows the two halves sends them and Deezer is not asked.

What is accepted goes through the same `Ingest` a polled source uses, so a
song already on the list, owned or ignored gains a source row and nothing else.

A song that is new to the list is also handed to `cart`, for each shop set to
take one into its basket. Only from here: a love read off a profile is a taste,
where naming one song is close to an order for it.

`remove` is the way back: the caller no longer wants the song. It finds the
song by the same identity `add` files it under, drops this source's rows, and
deletes the track only while it is still just queued and no other source wants
it. A song already bought, owned or ignored stays as it is, and so does one a
polled source still lists, which would only come back at its next poll.
"""

from __future__ import annotations

from typing import Any

from . import cart, enrich, identity
from .errors import LibwishError
from .http import HttpClient
from .log import get
from .models import LovedTrack

log = get("want")

#: The source id every row from here carries. The interface prints it with the
#: underscore as a space.
SOURCE_ID = "song_search"

DEEZER_TRACK = "https://api.deezer.com/track"

#: How many results may be looked up for their full credits on one request.
#: Each is another call to a shared, rate limited API.
MAX_CREDIT_LOOKUPS = 3

#: Longer than any artist and title, short enough to keep a mistaken payload
#: out of a Deezer query string.
MAX_QUERY = 300


class Unmatched(LibwishError):
    """No catalogue entry reproduces the string that was asked for."""


def split(http: HttpClient, query: str, *, throttle: Any = None) -> tuple[str, str]:
    """The artist and title an undivided `query` names, as Deezer spells them.

    Raises `Unmatched` when no result accounts for the whole query. The title
    is tried in full first and then as `title_short`, which is the same title
    with its bracketed remaster or version note left off: Song Search names the
    song, not the pressing.

    A result whose title is one end of the query and whose artist is not the
    other end gets a second look, because a recogniser may name any credited
    artist. `Stevie Wonder Ebony and Ivory` is Paul McCartney's track on
    Deezer, with Stevie Wonder among its contributors, and it is filed under
    the artist the catalogue leads with, which is the one a shop will too.
    """
    wanted = identity.fold(query)
    if not wanted:
        raise Unmatched("nothing to look up")
    rows = enrich._one_search(http, query, throttle=throttle)
    credited: list[tuple[dict, str, str, str]] = []
    for key in ("title", "title_short"):
        for row in rows:
            artist = str((row.get("artist") or {}).get("name") or "").strip()
            title = str(row.get(key) or "").strip()
            if not artist or not title:
                continue
            a, t = identity.fold(artist), identity.fold(title)
            if wanted in (f"{a} {t}", f"{t} {a}"):
                return artist, title
            rest = _other_end(wanted, t)
            if rest and row.get("id") and len(credited) < MAX_CREDIT_LOOKUPS \
                    and all(row["id"] != seen[0].get("id") for seen in credited):
                credited.append((row, artist, title, rest))
    for row, artist, title, rest in credited:
        if rest in _contributors(http, row["id"], throttle=throttle):
            return artist, title
    raise Unmatched(f"no catalogue entry is exactly {query!r}")


def _other_end(wanted: str, title: str) -> str:
    """What is left of `wanted` once `title` is taken off either end, or ""."""
    if title and wanted.endswith(f" {title}"):
        return wanted[: -len(title) - 1]
    if title and wanted.startswith(f"{title} "):
        return wanted[len(title) + 1:]
    return ""


def _contributors(http: HttpClient, deezer_id: Any, *, throttle: Any = None) -> set[str]:
    """Every artist Deezer credits on one track, folded."""
    (throttle or enrich.DEEZER).wait()
    try:
        payload = http.get(f"{DEEZER_TRACK}/{deezer_id}").json()
    except LibwishError as exc:
        log.warning("deezer track lookup failed", context={"id": deezer_id, "err": str(exc)})
        return set()
    people = payload.get("contributors") if isinstance(payload, dict) else None
    return {identity.fold(str(p.get("name") or "")) for p in (people or [])
            if isinstance(p, dict)} - {""}


def add(svc: Any, *, query: str = "", artist: str = "", title: str = "",
        heard_at: int | None = None, http: HttpClient | None = None,
        throttle: Any = None) -> dict:
    """Put one asked-for song on the want list and say what became of it.

    `added` is false when the song was already known, in which case `status`
    is the existing row's: `queued`, `owned` or `ignored`.
    """
    from .runtime import Ingest

    artist, title, query = artist.strip(), title.strip(), query.strip()
    if not (artist and title):
        artist, title = split(http or enrich.http_client(svc), query[:MAX_QUERY],
                              throttle=throttle)
    loved = LovedTrack(
        source_id=SOURCE_ID,
        # One source row per hearing of a song, so hearing it again a month
        # later is recorded and asking twice for one hearing is not.
        source_item_id=f"{heard_at or 0}:{identity.fold(artist)}:{identity.fold(title)}",
        loved_at=heard_at,
        artist=artist,
        title=title,
    )
    added = Ingest(svc)._one(SOURCE_ID, loved)
    conn = svc.db()
    try:
        row = conn.execute(
            "SELECT t.id, t.status FROM tracks t JOIN track_sources s ON s.track_id = t.id"
            " WHERE s.source_id = ? AND s.source_item_id = ?",
            (SOURCE_ID, loved.source_item_id),
        ).fetchone()
    finally:
        conn.close()
    log.info("song asked for", context={"artist": artist, "title": title, "added": added})
    if added and row:
        cart.enqueue(svc, row[0], cart.stores_carting(svc))
    return {"id": row[0] if row else None, "status": row[1] if row else "queued",
            "artist": artist, "title": title, "added": added}


def remove(svc: Any, *, artist: str, title: str) -> dict:
    """Take an asked-for song off the want list, and say what became of it.

    `removed` is true when the track itself was deleted. Asking to remove a song
    that is not on the list, or that is past wanting, succeeds and removes
    nothing; `status` is then the row's own, or null when there is none.
    """
    from .db import transaction

    artist, title = artist.strip(), title.strip()
    ident = identity.from_loved_track(LovedTrack(
        source_id=SOURCE_ID, source_item_id="", loved_at=None, artist=artist, title=title))
    conn = svc.db()
    try:
        with transaction(conn):
            track_id = identity.find_existing(conn, ident)
            row = conn.execute("SELECT status FROM tracks WHERE id=?", (track_id,)).fetchone() \
                if track_id is not None else None
            status = row[0] if row else None
            removed = False
            if status == "queued":
                conn.execute("DELETE FROM track_sources WHERE track_id=? AND source_id=?",
                             (track_id, SOURCE_ID))
                others = conn.execute(
                    "SELECT 1 FROM track_sources WHERE track_id=? LIMIT 1", (track_id,)).fetchone()
                merged = conn.execute(
                    "SELECT 1 FROM tracks WHERE merged_into=? LIMIT 1", (track_id,)).fetchone()
                if not others and not merged:
                    conn.execute("DELETE FROM tracks WHERE id=?", (track_id,))
                    removed = True
    finally:
        conn.close()
    log.info("song no longer wanted",
             context={"artist": artist, "title": title, "removed": removed, "status": status})
    if removed:
        svc.bus.publish("track.removed", id=track_id, reason="unwanted")
    return {"id": track_id, "status": status, "artist": artist, "title": title,
            "removed": removed}
