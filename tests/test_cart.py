"""Putting a wanted song in a shop's basket.

Three things are worth guarding, and each is a way of adding the wrong thing or
believing an add that did not happen: which search result is taken, whether the
shop's own reply is trusted, and whether a track can be added twice.
"""

from __future__ import annotations

import html as H
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from libwish import cart
from libwish.errors import StoreAuthError
from libwish.http import Response
from libwish.models import TrackQuery
from libwish.stores.qobuz import QobuzStore


def a_result(track_id: str, title: str, artist: str, album: str) -> str:
    """One search result, in the shape the us-en storefront renders it.

    Transcribed from the live results page for a track search and reduced to
    the elements that carry a field. The escaping is the storefront's: the
    button's attributes have every `/`, space and bullet as a character
    reference, where the visible text does not.
    """
    def attr(text: str) -> str:
        return (H.escape(text, quote=True).replace("/", "&#x2F;").replace(" ", "&#x20;")
                .replace("•", "&#x2022;").replace("(", "&#x28;").replace(")", "&#x29;"))
    return f"""
        <li> <div class="ListItem">
            <a href="/us-en/album/an-album/abc123" title="More details on by {H.escape(artist)}.">
                <img class="ListItem__cover" src="cover.jpg" loading="lazy"/> </a>
            <div class="ListItem__titleWithArtists">
                <a href="/us-en/album/an-album/abc123" class="ListItem__title"
                   title="{H.escape(title, quote=True)}" data-title="" role="tooltip">
                    {H.escape(title)} </a>
                <p class="ListItem__artists"> {H.escape(artist)} • {H.escape(album)} </p>
            </div>
            <div class="ListItemActions"> <div class="ListItemActionsContainer">
                <button id="button-1" type="button"
                    data-controller="eqho--bases--button&#x20;eqho--modules--purchase-modal-launcher"
                    data-eqho--modules--purchase-modal-launcher-url-value="{attr('/v4/ajax/purchase-modal/track/' + track_id)}"
                    data-eqho--modules--purchase-modal-launcher-title-value="{attr(title)}"
                    data-eqho--modules--purchase-modal-launcher-subtitle-value="{attr('Track • ' + artist)}">
                </button> </div> </div>
        </div> </li>"""


def an_offer(offer_id: str, quality: str, price: str) -> str:
    """One quality in the purchase dialog, transcribed the same way."""
    return f"""
        <div class="relative inline-block isolate group " data-offer-value="{offer_id}" >
            <input type="radio" id="offer-item-77" name="eqho-purchase-modal-offer"
                   value="{offer_id}" class="sr-only peer"
                   aria-labelledby="offer-item-77-label&#x20;offer-item-77-price" />
            <label for="offer-item-77"> <div>
                <span id="offer-item-77-label" class="truncate" title="{quality}" > {quality} </span>
                <div id="offer-item-77-price" class="flex gap-8 items-center">
                    <span class="font-bold"> {price} </span> </div>
            </div> </label>
        </div>"""


def a_store(pages: dict[str, str]) -> QobuzStore:
    """A Qobuz provider answering each path with the page given for its prefix."""
    quiet = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    store = QobuzStore(SimpleNamespace(log=quiet, conf=lambda key: None))
    store.requested = []

    def get(path, **kw):
        store.requested.append((path, kw))
        body = next(page for prefix, page in pages.items() if path.startswith(prefix))
        return Response(200, "https://www.qobuz.com" + path, body.encode())

    store._http = SimpleNamespace(get=get)
    return store


class ReadingTheStorefront(unittest.TestCase):
    def test_a_result_is_read_from_the_button_that_buys_it(self):
        store = a_store({"/us-en/search/tracks/": a_result(
            "274179370", "She Says  (2005 Re-record)", "Howie Day", "Australia")})
        results = store.shop_search(TrackQuery(artist="Howie Day", title="She Says"))
        self.assertEqual(results, [{"track_id": "274179370",
                                    "title": "She Says (2005 Re-record)",
                                    "artist": "Howie Day", "album": "Australia"}])
        self.assertEqual(store.requested[0][0], "/us-en/search/tracks/Howie%20Day%20She%20Says")

    def test_the_search_is_asked_for_the_way_a_browser_asks(self):
        # The storefront answers 403 to a search carrying only a user agent.
        store = a_store({"/us-en/search/tracks/": ""})
        store.shop_search(TrackQuery(artist="a", title="b"))
        sent = store.requested[0][1]["headers"]
        self.assertEqual(sent["Sec-Fetch-Mode"], "navigate")
        self.assertIn("sec-ch-ua", sent)

    def test_a_result_with_nothing_to_buy_is_not_a_result(self):
        streaming_only = a_result("1", "A Song", "An Act", "An Album")
        streaming_only = streaming_only[:streaming_only.index("<button")] + "</div></div></div></li>"
        store = a_store({"/us-en/search/tracks/": streaming_only + a_result("2", "B", "C", "D")})
        results = store.shop_search(TrackQuery(artist="x", title="y"))
        self.assertEqual([r["track_id"] for r in results], ["2"])

    def test_offers_come_back_best_quality_first_whatever_order_the_page_has(self):
        page = (an_offer("11", "CD Quality", "$1.89") + an_offer("12", "Hi-Res 44.1 kHz", "$2.09")
                + an_offer("13", "Hi-Res 96 kHz", "$2.19"))
        offers = a_store({"/v4/ajax/purchase-modal/track/": page}).purchase_offers("5")
        self.assertEqual([(o["offer_id"], o["quality"], o["price"]) for o in offers],
                         [("13", "Hi-Res 96 kHz", "$2.19"), ("12", "Hi-Res 44.1 kHz", "$2.09"),
                          ("11", "CD Quality", "$1.89")])

    def test_a_guests_basket_is_not_the_accounts(self):
        guest = '{"gtm": {"user": {"id": ""}}, "navbar": {"cartCount": 3}}'
        store = a_store({"/v4/ajax/user-information": guest})
        store.ctx.creds = SimpleNamespace(revive=lambda: False)
        with self.assertRaises(StoreAuthError):
            store.cart_count()

    def test_the_count_is_the_signed_in_accounts(self):
        mine = '{"gtm": {"user": {"id": "42"}}, "navbar": {"cartCount": 3}}'
        self.assertEqual(a_store({"/v4/ajax/user-information": mine}).cart_count(), 3)


class SwitchedOnByItsOwnSetting(unittest.TestCase):
    def store(self, value):
        return QobuzStore(SimpleNamespace(
            log=None, conf=lambda key: value if key == "auto_cart" else None))

    def test_off_unless_the_setting_says_on(self):
        self.assertEqual([self.store(v).auto_cart for v in (None, "", "0", "1", "true", "On")],
                         [False, False, False, True, True, True])


def results(*rows):
    return [{"track_id": str(i), "title": t, "artist": a, "album": "An Album"}
            for i, (a, t) in enumerate(rows, 1)]


class WhichResultIsTaken(unittest.TestCase):
    def test_the_song_is_taken_over_the_tribute_ranked_above_it(self):
        chosen, note = cart.choose("Pink Floyd", "The Happiest Days of Our Lives", results(
            ("Brit Floyd", "The Happiest Days of Our Lives (Live)"),
            ("Karaoke Hits", "The Happiest Days of Our Lives (Karaoke Version)"),
            ("Pink Floyd", "The Happiest Days of Our Lives")))
        self.assertEqual((chosen["track_id"], note), ("3", ""))

    def test_two_pressings_of_the_song_go_by_the_shops_ranking(self):
        chosen, note = cart.choose("Howie Day", "She Says", results(
            ("Howie Day", "She Says"), ("Howie Day", "She Says")))
        self.assertEqual((chosen["track_id"], note), ("1", ""))

    def test_a_remaster_is_taken_only_when_no_plain_version_is_listed(self):
        remaster = ("Fleetwood Mac", "Sara (2015 Remaster)")
        chosen, note = cart.choose("Fleetwood Mac", "Sara", results(remaster))
        self.assertEqual((chosen["track_id"], note), ("1", "remaster"))
        chosen, note = cart.choose("Fleetwood Mac", "Sara",
                                   results(remaster, ("Fleetwood Mac", "Sara")))
        self.assertEqual((chosen["track_id"], note), ("2", ""))

    def test_a_duet_sold_under_one_of_its_two_acts_is_taken(self):
        duet = ("Drew Holcomb & Ellie Holcomb", "Feels Like Home")
        chosen, note = cart.choose(*duet, results(
            ("Chantal Kreviazuk", "Feels Like Home"),
            ("Drew Holcomb", "Feels Like Home (Live)"),
            ("Drew Holcomb", "Feels Like Home")))
        self.assertEqual((chosen["track_id"], note), ("3", "credit"))
        chosen, note = cart.choose(*duet, results(("Drew Holcomb", "Feels Like Home"), duet))
        self.assertEqual((chosen["track_id"], note), ("2", ""))

    def test_a_one_word_piece_of_a_joint_credit_is_not_an_act(self):
        chosen, _ = cart.choose("Crosby, Stills & Nash", "Southern Cross",
                                results(("Nash", "Southern Cross")))
        self.assertIsNone(chosen)

    def test_a_live_cut_is_never_the_fallback(self):
        chosen, note = cart.choose("Howie Day", "She Says", results(
            ("Howie Day", "She Says (Live)"), ("Howie Day", "She Says (Live / Remastered)")))
        self.assertIsNone(chosen)
        self.assertEqual(note, "nothing the shop listed is this song")

    def test_nothing_listed_is_said_as_such(self):
        self.assertEqual(cart.choose("a", "b", []), (None, "the shop listed nothing for it"))


class FakeShop:
    """A shop with a basket, whose add may or may not do anything."""

    id = "qobuz"
    name = "Qobuz"
    auto_cart = True

    def __init__(self, listing, offers, *, add_works=True):
        self.listing, self.offers, self.add_works = listing, offers, add_works
        self.basket: list[str] = []
        self.searches = 0

    def shop_search(self, q):
        self.searches += 1
        return self.listing

    def purchase_offers(self, track_id):
        return self.offers

    def cart_count(self):
        return len(self.basket)

    def add_to_cart(self, offer_id):
        if self.add_works:
            self.basket.append(offer_id)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for key, value in {
            "LW_CONFIG_DIR": str(self.tmp), "LW_MUSIC_DIR": str(self.tmp / "music"),
            "LW_LOG_LEVEL": "CRITICAL", "LW_RESCAN_CMD": "",
        }.items():
            os.environ[key] = value
        from libwish.settings import Settings
        from libwish.web.app import create_app
        self.app = create_app(Settings.from_env(), start_workers=False)
        self.svc = self.app.extensions["libwish"]
        self.client = self.app.test_client()
        self.shop = FakeShop(results(("Howie Day", "She Says")),
                             [{"offer_id": "964", "quality": "CD Quality", "price": "$1.99"}])
        self.svc.stores = {"qobuz": self.shop}
        cart.register(self.svc, self.svc.stores)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def want(self, **song):
        song = song or {"artist": "Howie Day", "title": "She Says"}
        return self.client.post("/api/want", json=song).get_json()["id"]

    def run_jobs(self):
        """Run what is queued, on this thread, and return the jobs' states."""
        while (job := self.svc.jobs._take()) is not None:
            self.svc.jobs._run_one(job)
        return [(j["kind"], j["state"]) for j in self.svc.jobs.recent() if j["kind"] == "cart"]

    def record(self):
        conn = self.svc.db()
        try:
            return [tuple(r) for r in conn.execute(
                "SELECT state, store_track_id, offer_id, quality, price FROM cart_adds")]
        finally:
            conn.close()

    def test_a_song_asked_for_lands_in_the_basket_at_the_best_quality(self):
        self.want()
        self.assertEqual(self.run_jobs(), [("cart", "finished")])
        self.assertEqual(self.shop.basket, ["964"])
        self.assertEqual(self.record(), [("carted", "1", "964", "CD Quality", "$1.99")])

    def test_an_add_the_basket_does_not_show_is_not_called_done(self):
        self.shop.add_works = False
        self.want()
        self.run_jobs()
        self.assertEqual([r[0] for r in self.record()], ["unconfirmed"])

    def test_a_song_the_shop_does_not_sell_is_recorded_and_adds_nothing(self):
        self.shop.listing = results(("Some Tribute", "She Says"))
        self.want()
        self.assertEqual(self.run_jobs(), [("cart", "finished")])
        self.assertEqual((self.shop.basket, [r[0] for r in self.record()]), ([], ["unavailable"]))

    def test_hearing_a_song_again_does_not_add_it_again(self):
        track_id = self.want()
        self.run_jobs()
        cart.enqueue(self.svc, track_id, ["qobuz"])
        self.run_jobs()
        self.assertEqual((self.shop.basket, self.shop.searches), (["964"], 1))

    def test_a_song_already_in_the_library_is_not_added(self):
        from tests.test_library import a_flac
        a_flac(self.tmp / "music" / "x.flac", ARTIST="Howie Day", TITLE="She Says")
        track_id = self.want()
        self.run_jobs()
        self.assertEqual((self.shop.basket, self.record()), ([], []))
        self.assertEqual(self.svc.tracks.get(track_id)["status"], "owned")

    def test_a_shop_not_set_to_cart_is_left_alone(self):
        self.shop.auto_cart = False
        self.want()
        self.assertEqual(self.run_jobs(), [])

    def test_a_love_read_from_a_profile_is_not_carted(self):
        from libwish.models import LovedTrack
        from libwish.runtime import Ingest
        Ingest(self.svc)._one("listenbrainz", LovedTrack(
            source_id="listenbrainz", source_item_id="x", loved_at=1,
            artist="Howie Day", title="She Says"))
        self.assertEqual(self.run_jobs(), [])

    def test_asking_by_hand_retries_what_was_unavailable_but_never_doubles_an_add(self):
        self.shop.listing = []
        track_id = self.want()
        self.run_jobs()
        self.shop.listing = results(("Howie Day", "She Says"))
        for _ in range(2):
            response = self.client.post(f"/api/cart/{track_id}?store=qobuz")
            self.assertEqual(response.status_code, 202)
            self.run_jobs()
        self.assertEqual(self.shop.basket, ["964"])

    def test_asking_by_hand_for_a_shop_with_no_basket_is_404(self):
        track_id = self.want()
        self.assertEqual(self.client.post(f"/api/cart/{track_id}?store=bandcamp").status_code, 404)
        self.assertEqual(self.client.post("/api/cart/999?store=qobuz").status_code, 404)


if __name__ == "__main__":
    unittest.main()
