"""Qobuz, as a store you already bought from.

Qobuz publishes no purchase API, so ownership is read from the server-rendered
download pages with the logged-in session cookie.

Every purchase is one row of the downloads table, and the row's own markup
names each field: the track title as an attribute on the title link, the album
and the performer as their own links beside it, and a download link carrying
the two numbers that identify the purchase.

    /account/download/68647832/6
                      ^ order  ^ line

The order is the transaction and the line is the item within it, so neither
number identifies a purchase on its own. Buying five tracks at once produces
five rows sharing one order, whose lines are not necessarily consecutive.
Reading only line 1, which is what this did until the markup was looked at
properly, collapses such an order into a single purchase and loses the rest
without saying so.

The table is paged, ten rows at a time and newest first, so an order of eleven
tracks spills onto a second page. Every page is read before anything is
reported as owned.

What this provider must never do is decide whether a purchase is the track
someone asked for. It reports what it found; the pipeline matches. Scoring a
claim against the row as a whole is precisely how a request for CHVRCHES
"Lies" once collected their `Such Great Heights (From "Tell Me Lies Season
3")`: the word occurs in the tie-in credit. Reading each labelled field on its
own is what keeps an album and a credit out of a title.

The basket is the one place this writes to the account. It is reached the way
the storefront's own pages reach it: the track search a person would read, the
dialog listing the qualities a track is sold in, and the request the dialog's
button makes. Nothing is paid for from here; a basket is a list its owner
still has to check out.
"""

from __future__ import annotations

import html as H
import re
from pathlib import Path
from typing import Any, Iterator, Sequence

from ..errors import PermanentError, StoreAuthError, StoreFormatUnavailable, TransientError
from ..models import (
    Identifiers, OwnedItem, Offer, ProviderContext, StoreCapabilities,
    StoreHealth, TrackQuery,
)
from . import register

BASE = "https://www.qobuz.com"
DOWNLOADS_PATH = "/profile/downloads/track"

# Qobuz format ids, best first within each family. 27 is 192kHz hi-res, 7 is
# 96kHz hi-res, 6 is CD-quality FLAC, 5 is MP3.
FORMAT_IDS = {"flac": (27, 7, 6), "mp3": (5,)}
FORMAT_NAMES = {27: "hi-res-192", 7: "hi-res", 6: "CD-FLAC", 5: "MP3"}

# The class the storefront marks each purchase with. Splitting on it is what
# bounds a row, so every field below is searched within one purchase rather
# than across a window that may have run into its neighbour.
_ROW_CLASS = "account-purchases__table-row"

_LINK = re.compile(r"/account/download/(\d+)/(\d+)")
_TITLE = re.compile(r'"account-purchases__album-title"\s*>(.*?)</span>', re.S)
_ALBUM = re.compile(r'account-purchases__track--favorites"[^>]*>(.*?)</a>', re.S)
_ARTIST = re.compile(r'"account-purchases__album-artist"\s*>(.*?)</span>', re.S)
_QUALITY = re.compile(
    r'table-header--quality.*?"account-purchases__date"\s*>(.*?)</span>', re.S)
_DATE = re.compile(
    r'table-header--date.*?"account-purchases__date"\s*>(.*?)</span>', re.S)
# The exact string a link states, where the element's own text is the same
# name padded with the template's indentation.
_ATTR_TITLE = re.compile(r'title="([^"]*)"')


SEARCH_PATH = "/us-en/search/tracks/"
ACCOUNT_INFO_PATH = "/v4/ajax/user-information"
ADD_TO_CART_PATH = "/v4/ajax/add-cart"

# What a browser sends when a person follows a link. The storefront's search
# page answers 403 to a request carrying only a user agent; the account pages
# do not care. Measured from urllib on 2026-12-05 and again on 2026-12-06.
_NAVIGATION = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "sec-ch-ua": '"Chromium";v="128", "Not;A=Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
}
# The same for a request the page's own script makes.
_SCRIPTED = {
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "X-Requested-With": "XMLHttpRequest",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Referer": f"{BASE}/us-en/shop",
}

# One search result is one `ListItem`, and the button that opens its purchase
# dialog states the track id, the title and the artist as attributes of its
# own. Those are read in preference to the visible text, where the artist and
# the album share one paragraph.
_RESULT = '<div class="ListItem">'
_LAUNCH = "purchase-modal-launcher-"
_RESULT_URL = re.compile(_LAUNCH + r'url-value="([^"]*)"')
_RESULT_TRACK = re.compile(r"/purchase-modal/track/(\d+)")
_RESULT_TITLE = re.compile(_LAUNCH + r'title-value="([^"]*)"')
_RESULT_SUBTITLE = re.compile(_LAUNCH + r'subtitle-value="([^"]*)"')
_RESULT_BYLINE = re.compile(r'class="ListItem__artists"[^>]*>(.*?)</p>', re.S)
# Separates the kind from the artist in the button, and the artist from the
# album in the byline.
_BULLET = "•"

# One quality a track is sold in: a radio input inside an element carrying the
# offer id, with the quality's name and the price as labelled children.
_OFFER = re.compile(r'data-offer-value="(\d+)"')
_OFFER_LABEL = re.compile(r'id="offer-item-\d+-label"[^>]*\btitle="([^"]*)"')
_OFFER_PRICE = re.compile(r'id="offer-item-\d+-price"[^>]*>\s*<span[^>]*>(.*?)</span>', re.S)
_KHZ = re.compile(r"([\d.]+)\s*kHz", re.I)


def _unescape(text: str) -> str:
    """Attribute text as written: the storefront escapes `/` and spaces too."""
    return re.sub(r"\s+", " ", H.unescape(text)).strip()


def _quality_rank(label: str) -> tuple[int, float]:
    """Sort key putting the best quality first: hi-res by sample rate, then CD."""
    low = label.lower()
    khz = _KHZ.search(label)
    rate = float(khz.group(1)) if khz else 0.0
    if "hi-res" in low or "hi res" in low:
        return (0, -rate)
    if "cd" in low or "flac" in low:
        return (1, -rate)
    return (2, -rate)


def _strip_html(fragment: str) -> str:
    return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


@register
class QobuzStore:
    id = "qobuz"
    name = "Qobuz"
    auth_kind = "cookie"
    capabilities = StoreCapabilities(
        search=False,            # no public search API, only a deep link
        deep_link=True,
        enumerate_owned=True,
        download=True,
        release_granular=False,  # track purchases are already individual
        async_prepare=False,
        formats=("flac", "mp3"),
    )

    def __init__(self, ctx: ProviderContext) -> None:
        self.ctx = ctx
        self.log = ctx.log
        self._http = None
        # The last complete listing: the purchases its first page named, and
        # the rows of every page.
        self._listing: tuple[list[str], list[dict[str, str]]] | None = None

    @property
    def http(self):
        """The session-backed client.

        Requested lazily so that constructing the provider does not require a
        live credential, which is what lets the interface list a store the user
        has not connected yet.
        """
        if self._http is None:
            self._http = self.ctx.creds.http_client(base_url=BASE)
        return self._http

    # --- health ---------------------------------------------------------

    def check(self) -> StoreHealth:
        import time

        try:
            res = self.http.get(DOWNLOADS_PATH)
        except Exception as exc:
            return StoreHealth(ok=False, authed=False, detail=f"cannot reach Qobuz: {exc}",
                               checked_at=int(time.time()), owned_count=None)
        if self._is_signin(res):
            return StoreHealth(ok=True, authed=False, detail="signed out",
                               checked_at=int(time.time()), owned_count=None)
        page = res.text()
        # One page is all this reads, so it only knows the total when there is
        # no second one.
        count = None if self._has_page(page, 2) else len(self._rows(page))
        return StoreHealth(ok=True, authed=True, detail="", checked_at=int(time.time()),
                           owned_count=count)

    @staticmethod
    def _is_signin(res: Any) -> bool:
        """Whether this response is the sign-in form rather than the account.

        Signed out, Qobuz redirects to the sign-in page and answers 200, so the
        status cannot tell us and the address the response finally came from
        is the fact that can. The body is the wrong place to look: on a real
        signed-out page the first mention of the sign-in path is around 75,000
        characters in, past any window worth scanning, which is why a signed
        out session used to read as an account owning nothing.
        """
        from urllib.parse import urlsplit

        return urlsplit(getattr(res, "url", "") or "").path.rstrip("/").endswith("/signin")

    # --- discovery ------------------------------------------------------

    def buy_url(self, q: TrackQuery) -> str:
        from urllib.parse import quote

        return f"{BASE}/us-en/search/tracks/" + quote(f"{q.artist} {q.title}")

    def find_offers(self, q: TrackQuery, limit: int = 5) -> list[Offer]:
        """Empty by design.

        Qobuz exposes no search endpoint that works without an application id we
        do not have. Returning [] is honest; the deep link from `buy_url` is how
        a user reaches the store. `shop_search` reads the storefront's results
        page, whose rows name a track to put in the basket and link only to the
        album it is on, so they are not product links to offer here.
        """
        return []

    # --- the basket -----------------------------------------------------

    @property
    def auto_cart(self) -> bool:
        """Whether a song asked for by name should be put in the basket."""
        conf = getattr(self.ctx, "conf", None)
        return (conf("auto_cart") or "").lower() in ("1", "true", "yes", "on") if conf else False

    def shop_search(self, q: TrackQuery) -> list[dict[str, str]]:
        """What the storefront's own track search lists for this song.

        Read from the page a person would be looking at, in the order the shop
        ranks it, and not filtered: the first result is routinely a tribute act
        or a karaoke cut, and telling those from the song is the matcher's job.
        Each result is its `track_id`, `title`, `artist` and `album`.
        """
        from urllib.parse import quote

        page = self.http.get(SEARCH_PATH + quote(f"{q.artist} {q.title}"),
                             headers=_NAVIGATION).text()
        return self._results(page)

    @staticmethod
    def _results(page: str) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        for block in page.split(_RESULT)[1:]:
            url = _RESULT_URL.search(block)
            track = _RESULT_TRACK.search(H.unescape(url.group(1))) if url else None
            title = _RESULT_TITLE.search(block)
            subtitle = _RESULT_SUBTITLE.search(block)
            if track is None or title is None or subtitle is None:
                continue        # sold as part of an album only, or not sold at all
            byline = _RESULT_BYLINE.search(block)
            album = _strip_html(byline.group(1)).rpartition(_BULLET)[2] if byline else ""
            found.append({
                "track_id": track.group(1),
                "title": _unescape(title.group(1)),
                "artist": _unescape(subtitle.group(1)).partition(_BULLET)[2].strip(),
                "album": album.strip(),
            })
        return found

    def purchase_offers(self, track_id: str) -> list[dict[str, str]]:
        """The qualities one track is sold in, best first.

        Each is its `offer_id`, which is what the basket takes, with the
        `quality` and `price` as the shop words them.
        """
        page = self.http.get(f"/v4/ajax/purchase-modal/track/{track_id}",
                             headers=_SCRIPTED).text()
        offers: list[dict[str, str]] = []
        blocks = _OFFER.split(page)[1:]
        for offer_id, block in zip(blocks[0::2], blocks[1::2]):
            label = _OFFER_LABEL.search(block)
            price = _OFFER_PRICE.search(block)
            offers.append({
                "offer_id": offer_id,
                "quality": _unescape(label.group(1)) if label else "",
                "price": _strip_html(price.group(1)) if price else "",
            })
        return sorted(offers, key=lambda o: _quality_rank(o["quality"]))

    def cart_count(self) -> int:
        """How many items the signed-in account's basket holds.

        The same answer the page header draws its basket badge from. A guest
        has a basket too, so the count alone would let an add land where its
        owner will never look: the account id in the reply is what says whose
        basket this is.
        """
        info = self._account_info()
        if not self._signed_in(info) and self._signed_back_in():
            info = self._account_info()
        if not self._signed_in(info):
            raise StoreAuthError("Qobuz session is not signed in", code="signed_out",
                                 provider_id=self.id)
        try:
            return int((info.get("navbar") or {}).get("cartCount") or 0)
        except (TypeError, ValueError):
            raise PermanentError("Qobuz did not state a basket count", code="no_cart_count",
                                 provider_id=self.id) from None

    def _account_info(self) -> dict:
        from base64 import b64encode

        source = b64encode(f"{BASE}/us-en/shop".encode()).decode()
        body = self.http.get(ACCOUNT_INFO_PATH, headers=_SCRIPTED,
                             params={"context": "shop", "urlSource": source}).json()
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _signed_in(info: dict) -> bool:
        user = (info.get("gtm") or {}).get("user")
        return bool(isinstance(user, dict) and user.get("id"))

    def add_to_cart(self, offer_id: str) -> None:
        """Ask for one offer to be put in the basket.

        Says nothing about whether it was. The endpoint answers success for an
        offer id that does not exist, so the caller compares `cart_count`
        before and after.
        """
        self.http.get(ADD_TO_CART_PATH, headers=_SCRIPTED, params={"articleId": offer_id})

    # --- ownership ------------------------------------------------------

    def list_owned(self, since: int | None = None) -> Iterator[OwnedItem]:
        res = self.http.get(DOWNLOADS_PATH)
        if self._is_signin(res) and self._signed_back_in():
            res = self.http.get(DOWNLOADS_PATH)
        if self._is_signin(res):
            raise StoreAuthError("Qobuz session is not signed in", code="signed_out",
                                 provider_id=self.id)
        for row in self._every_row(res.text()):
            item = self._owned_item(row)
            if item is not None:
                yield item

    def _every_row(self, first: str) -> list[dict[str, str]]:
        """Every purchase in the account, given the first page of the listing.

        The later pages are fetched only when the first one has changed. A new
        purchase always arrives at the top, so an unchanged first page means
        unchanged pages behind it, and a sweep that runs every minute costs one
        request rather than one per ten purchases ever made.

        Remembered only once the last page has been read. A walk that fails
        part way raises, because a short listing is indistinguishable from an
        account that owns less.
        """
        rows = self._rows(first)
        top = [self._row_key(row) for row in rows]
        if self._listing is not None and self._listing[0] == top:
            return self._listing[1]

        seen = set(top)
        page, number = first, 1
        while self._has_page(page, number + 1):
            number += 1
            res = self.http.get(DOWNLOADS_PATH, params={"page": number})
            if self._is_signin(res):
                raise StoreAuthError("Qobuz session is not signed in", code="signed_out",
                                     provider_id=self.id)
            page = res.text()
            # A purchase made during the walk pushes a row already read onto
            # the next page. A page of nothing else is the listing repeating.
            fresh = [row for row in self._rows(page) if self._row_key(row) not in seen]
            if not fresh:
                break
            seen.update(self._row_key(row) for row in fresh)
            rows.extend(fresh)
        self._listing = (top, rows)
        return rows

    @staticmethod
    def _has_page(page: str, number: int) -> bool:
        """Whether this page of the listing links to page `number`."""
        return re.search(rf"{DOWNLOADS_PATH}\?page={number}(?!\d)", page) is not None

    @staticmethod
    def _row_key(row: dict[str, str]) -> str:
        """Order and line together, because neither is unique on its own.

        One order covers every track bought together, and line numbers restart
        with each order.
        """
        return f'{row["order"]}/{row["line"]}'

    def _signed_back_in(self) -> bool:
        """Have the session revived; whether there is now a live one to use.

        The purchase sweep is what meets a dead session first, minutes after it
        dies, where the keeper's own probe is hours apart.
        """
        creds = getattr(self.ctx, "creds", None)
        if creds is None or not creds.revive():
            return False
        # The client in hand was built around the jar that just died.
        self._http = None
        return True

    def expand(self, item: OwnedItem) -> Iterator[OwnedItem]:
        """Nothing to expand: the listing is already one row per track.

        An order containing several tracks is not a container in the sense this
        hook exists for. Its tracks are separate rows carrying separate download
        links, so they arrive from `list_owned` already separated.
        """
        yield item

    @classmethod
    def _rows(cls, page: str) -> list[dict[str, str]]:
        """Each purchase, as the fields its own markup labels.

        A block with no download link is not a purchase: the split also yields
        whatever precedes the first row, and the table's own furniture.
        """
        rows: list[dict[str, str]] = []
        for block in page.split(_ROW_CLASS)[1:]:
            link = _LINK.search(block)
            if link is None:
                continue
            order, line = link.groups()
            rows.append({
                "order": order,
                "line": line,
                "title": cls._field(block, _TITLE),
                "album": cls._field(block, _ALBUM),
                "artist": cls._field(block, _ARTIST),
                "quality": cls._field(block, _QUALITY),
                "date": cls._field(block, _DATE),
            })
        return rows

    @staticmethod
    def _field(block: str, pattern: re.Pattern[str]) -> str:
        """One labelled field of a row, preferring what a link states exactly.

        The element's text is the same name wrapped in template indentation,
        which collapses cleanly enough, but a `title` attribute is the name
        with nothing around it and is used wherever the markup carries one.
        """
        found = pattern.search(block)
        if found is None:
            return ""
        inner = found.group(1)
        stated = _ATTR_TITLE.search(inner)
        if stated is not None:
            return re.sub(r"\s+", " ", H.unescape(stated.group(1))).strip()
        return _strip_html(inner)

    def _owned_item(self, row: dict[str, str]) -> OwnedItem | None:
        if not row["title"]:
            # Reporting an item whose title could not be established would hand
            # the matcher a blank to score against, and a blank matches nothing
            # or everything depending on the comparison. Omit it instead.
            self.log.warning("could not recover a title",
                             context={"order": row["order"], "line": row["line"]})
            return None
        key = self._row_key(row)
        return OwnedItem(
            store=self.id,
            item_key=key,
            kind="track",
            artist=row["artist"],
            title=row["title"],
            release_title=row["album"] or None,
            parent_key=None,
            purchased_at=None,      # the row states a date, but not which way round
            duration_s=None,        # the download pages do not state a duration
            track_number=None,
            formats=("flac",) if "res" in row["quality"].lower() else ("flac", "mp3"),
            ids=Identifiers(store_track_id=key),
            raw={"order": row["order"], "line": row["line"], "album": row["album"],
                 "quality": row["quality"], "purchased_on": row["date"]},
        )

    # --- fetch ----------------------------------------------------------

    def download(self, item: OwnedItem, dest_dir: Path, prefer: Sequence[str],
                 progress) -> "DownloadResult":
        from ..models import DownloadResult

        order, line = self._key_parts(item)
        token = (item.raw or {}).get("download_id") or self._download_id(order, line)
        if not token:
            raise StoreFormatUnavailable("no download link for this purchase",
                                         code="no_order", provider_id=self.id)

        codes: list[int] = []
        for family in prefer:
            codes.extend(FORMAT_IDS.get(family.lower(), ()))
        if not codes:
            raise StoreFormatUnavailable(f"Qobuz offers none of {list(prefer)}",
                                         code="no_format", provider_id=self.id)

        dest_dir.mkdir(parents=True, exist_ok=True)
        for code in codes:
            url = self._signed_url(order, line, token, code)
            if not url:
                continue
            result = self._fetch(url, dest_dir, code, progress)
            if result is not None:
                return DownloadResult(
                    path=result[0], requested_format=FORMAT_NAMES.get(code, str(code)),
                    bytes=result[1], source_host="qobuz", is_archive=False,
                    notes={"format_id": code},
                )
        raise StoreFormatUnavailable("no requested format could be downloaded",
                                     code="no_format", provider_id=self.id)

    @staticmethod
    def _key_parts(item: OwnedItem) -> tuple[str, str]:
        """The order and line this purchase was enumerated as.

        A key recorded before the line number was read is the order alone, and
        line 1 is the right reading of it: line 1 links are the only ones the
        reader of the time matched, so that is the purchase it filed.
        """
        raw = item.raw or {}
        if raw.get("order") and raw.get("line"):
            return str(raw["order"]), str(raw["line"])
        order, _, line = (item.item_key or "").partition("/")
        return order, line or "1"

    def _download_id(self, order: str, line: str) -> str | None:
        """The third number a signed download URL needs, from the options page.

        Only wanted at download time. Enumeration used to fetch this page for
        every row to recover an album name, which the listing states itself.
        """
        try:
            page = self.http.get(f"/account/download/{order}/{line}").text()
        except TransientError:
            raise
        except Exception as exc:
            self.log.warning("options page unreadable",
                             context={"order": order, "line": line, "err": str(exc)})
            return None
        found = re.search(rf"/account/download/track/{order}/{line}/(\d+)/", page)
        return found.group(1) if found else None

    def _signed_url(self, order: str, line: str, token: str, code: int) -> str | None:
        try:
            body = self.http.get(
                f"/account/download/track/{order}/{line}/{token}/{code}").json()
        except Exception:
            return None
        return body.get("url") if isinstance(body, dict) else None

    def _fetch(self, url: str, dest_dir: Path, code: int, progress) -> tuple[Path, int] | None:
        from urllib.parse import unquote

        resp = self.http.get(url)
        disposition = resp.headers.get("Content-Disposition", "")
        match = re.search(r'filename="([^"]+)"', disposition)
        name = unquote(match.group(1)) if match else f"qobuz_{code}.flac"
        dest = dest_dir / re.sub(r"[/:]", "-", name)
        dest.write_bytes(resp.body)
        size = dest.stat().st_size
        try:
            progress("download", bytes=size, total=size, format=FORMAT_NAMES.get(code))
        except Exception:
            pass        # progress reporting must never fail a download
        if size < 100_000:
            # Anything this small is an error page or a truncated transfer, not
            # audio. Verification proper is the pipeline's job, but publishing a
            # 2KB "file" would waste the whole claim.
            dest.unlink(missing_ok=True)
            return None
        return dest, size
