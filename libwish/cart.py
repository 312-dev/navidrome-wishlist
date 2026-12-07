"""Putting a wanted song in a shop's basket, so buying it is one checkout.

A song somebody asked for by name is usually one they mean to buy, and the
slow part of buying it is finding it: opening the shop, searching, telling the
song from the covers of it, picking a quality. This does that part and stops.
The basket is the hand-off. Nothing is paid for here and no payment detail is
ever held; the owner still reads the basket and checks out, which is also the
review of whatever this chose.

That review is why the bar is lower here than for a download. A claim spends
nothing but files audio into a library, so it refuses a remaster of the song
that was asked for. A basket line can be deleted before it costs anything, so
a remaster is taken when the shop sells no plain version, and the record says
so. So is a listing credited to one of the acts a joint credit names: a duet
asked for as `Drew Holcomb & Ellie Holcomb` is sold under `Drew Holcomb`, and
with no duration or ISRC on a search page to add to it, the matcher's score
for a partial credit stops short of its bar. Everything else the matcher
refuses stays refused: a live cut, a karaoke version or another act's cover is
not the song with a caveat.

Which version, when several pass, is the shop's own ranking. `match.best_match`
refuses two candidates that score alike because it cannot ask, and for a file
that is right; two pressings of one studio recording in a basket is a choice
its owner sees before paying.

A song already in the music directory is not added at all: `library` marks it
owned and the job ends there.

The shop's word is not taken for the add. Qobuz answers success for an offer
that does not exist, so the basket count is read before and after and a count
that did not move is recorded as unconfirmed, not as done.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from . import identity, library, match
from .db import transaction
from .log import get
from .models import Identifiers, TrackQuery

log = get("cart")

KIND = "cart"

# A version note that names only a newer master of the same recording, as
# `identity.parse_title` folds it: "2015 remaster", "remastered 2011",
# "2011 remastered version".
_MASTERING = re.compile(r"^(\d{4} )?remaster(ed)?( version)?( \d{4})?$")

# One add at a time. The proof of an add is the basket count moving by one,
# which two adds interleaved on the job queue's workers would each spoil for
# the other.
_one_at_a_time = threading.Lock()


def choose(artist: str, title: str, results: list[dict[str, str]]) -> tuple[dict | None, str]:
    """The search result to put in the basket, and what kind of match it is.

    The second value is "" for the song as asked, "credit" for one the shop
    credits to a single act of the several asked for, "remaster" for a
    remaster taken because no plain version was listed, and the reason when
    nothing is chosen.
    """
    if not results:
        return None, "the shop listed nothing for it"
    wanted = identity.build_identity(artist, title)
    scored = [(match.score(wanted, identity.build_identity(r["artist"], r["title"])), r)
              for r in results]

    passed = [(d.score, r) for d, r in scored if d.outcome != "refused"]
    if passed:
        best = max(score for score, _ in passed)
        return next(r for score, r in passed if score == best), ""

    for decision, result in scored:
        if decision.gate_failed is None and decision.matched_via != "fuzzy" \
                and _one_of_the_acts(wanted, result["artist"]):
            return result, "credit"

    if not wanted.title.version:
        for decision, result in scored:
            if decision.gate_failed != "VERSION_MISMATCH":
                continue
            version = identity.parse_title(result["title"]).version
            if version and all(_MASTERING.match(v) for v in version):
                return result, "remaster"
    return None, "nothing the shop listed is this song"


def _one_of_the_acts(wanted: identity.TrackIdentity, credit: str) -> bool:
    """Whether a shop's whole artist credit is one act of a joint credit."""
    whole = identity.normalize_artist(credit)[0]
    return any(name == whole and identity.artist_fragment_usable(name, index)
               for index, name in enumerate(wanted.artists) if index)


class CartPipeline:
    """The job that searches one shop for one track and adds what it finds."""

    def __init__(self, svc: Any, stores: dict[str, Any]) -> None:
        self.svc = svc
        self.stores = stores

    def __call__(self, job, progress) -> None:
        store = self.stores.get(job.provider_id or "")
        track = self.svc.tracks.get(job.track_id) if job.track_id else None
        if store is None or track is None or not hasattr(store, "add_to_cart"):
            return
        if track["status"] != "queued" or self._tried(track["id"], store.id):
            return
        # Checked here as well as when the track was listed: that check is a
        # job of its own and this one may have been taken first. The directory
        # is walked again whatever its age, since this is the step that spends.
        library.refresh(self.svc, force=True)
        if library.settle(self.svc, track):
            return

        query = TrackQuery(artist=track["artist"], title=track["title"], album=None,
                           duration_s=None, ids=Identifiers())
        result, note = choose(track["artist"], track["title"], store.shop_search(query))
        if result is None:
            self._record(track, store, "unavailable", detail=note)
            return
        offers = store.purchase_offers(result["track_id"])
        if not offers:
            self._record(track, store, "unavailable", result=result,
                         detail="the shop sells no download of it")
            return
        offer = offers[0]

        with _one_at_a_time:
            before = store.cart_count()
            store.add_to_cart(offer["offer_id"])
            after = store.cart_count()

        took = f'{result["artist"]} - {result["title"]}'
        if result["album"]:
            took += f' ({result["album"]})'
        if note == "remaster":
            took += ", a remaster, the only version listed"
        if note == "credit":
            took += ", credited to one of the acts asked for"
        if after == before + 1:
            self._record(track, store, "carted", result=result, offer=offer, detail=took)
        else:
            self._record(track, store, "unconfirmed", result=result, offer=offer,
                         detail=f"{took}: the basket held {before} before and {after} after")

    def _tried(self, track_id: int, store_id: str) -> bool:
        conn = self.svc.db()
        try:
            return conn.execute("SELECT 1 FROM cart_adds WHERE track_id=? AND store=?",
                                (track_id, store_id)).fetchone() is not None
        finally:
            conn.close()

    def _record(self, track: dict, store: Any, state: str, *, result: dict | None = None,
                offer: dict | None = None, detail: str = "") -> None:
        result, offer = result or {}, offer or {}
        conn = self.svc.db()
        try:
            with transaction(conn):
                conn.execute(
                    "INSERT OR REPLACE INTO cart_adds(track_id, store, state, store_track_id,"
                    " offer_id, quality, price, detail, at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (track["id"], store.id, state, result.get("track_id"),
                     offer.get("offer_id"), offer.get("quality"), offer.get("price"),
                     detail, int(time.time())))
        finally:
            conn.close()
        report = log.info if state == "carted" else log.warning
        report("basket " + state, context={
            "track": track["id"], "store": store.id, "quality": offer.get("quality"),
            "price": offer.get("price"), "detail": detail})


def stores_carting(svc: Any) -> list[str]:
    """The shops switched on to take a song the moment it is asked for."""
    return [store_id for store_id, store in (getattr(svc, "stores", None) or {}).items()
            if getattr(store, "auto_cart", False)]


def enqueue(svc: Any, track_id: int, store_ids: list[str]) -> list[int]:
    """Queue one basket job per shop for this track."""
    return [svc.jobs.enqueue(KIND, track_id=track_id, provider_id=store_id)
            for store_id in store_ids]


def forget(svc: Any, track_id: int, store_id: str) -> None:
    """Drop the record of an attempt that put nothing in the basket.

    What lets a person ask again for a track the shop did not have last time.
    A `carted` row stays: asking again for that one would add it twice.
    """
    conn = svc.db()
    try:
        with transaction(conn):
            conn.execute("DELETE FROM cart_adds WHERE track_id=? AND store=?"
                         " AND state != 'carted'", (track_id, store_id))
    finally:
        conn.close()


def register(svc: Any, stores: dict[str, Any]) -> None:
    """Wire the pipeline into the job queue."""
    svc.jobs.register(KIND, CartPipeline(svc, stores))
