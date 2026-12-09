"""A song asked for by name: splitting the string, and what the API answers.

The split is the part worth guarding. A phone sends one undivided string and a
catalogue's first answer for it is often not the song, so the assertions are
about which result is believed, not merely that one comes back.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

QUERY = "Fleetwood Mac You Make Loving Fun"

# In the order a catalogue might give them: a cover first, then the song under
# a remaster note, which is how Deezer lists most of an old record.
ROWS = [
    {"title": "You Make Loving Fun", "title_short": "You Make Loving Fun",
     "artist": {"name": "Cyndi Lauper"}},
    {"title": "You Make Loving Fun (2004 Remaster)", "title_short": "You Make Loving Fun",
     "artist": {"name": "Fleetwood Mac"}},
]


class Split(unittest.TestCase):
    def split(self, query, rows):
        from libwish import want
        with mock.patch("libwish.enrich._one_search", return_value=rows):
            return want.split(object(), query)

    def test_the_result_that_reproduces_the_string_wins_over_the_first_one(self):
        self.assertEqual(self.split(QUERY, ROWS), ("Fleetwood Mac", "You Make Loving Fun"))

    def test_title_before_artist_is_the_same_string(self):
        self.assertEqual(self.split("You Make Loving Fun Fleetwood Mac", ROWS),
                         ("Fleetwood Mac", "You Make Loving Fun"))

    def test_a_string_no_result_reproduces_is_refused(self):
        from libwish import want
        with self.assertRaises(want.Unmatched):
            self.split(QUERY, ROWS[:1])
        with self.assertRaises(want.Unmatched):
            self.split(QUERY, [])


class FakeHttp:
    """Answers a track lookup with a fixed list of contributors."""

    def __init__(self, names):
        self.names = names
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        names = self.names
        return type("R", (), {"json": lambda self: {"contributors": [{"name": n} for n in names]}})()


class Credits(unittest.TestCase):
    """A recogniser that names a credited artist the catalogue does not lead with."""

    ROWS = [{"id": 7, "title": "Ebony And Ivory", "title_short": "Ebony And Ivory",
             "artist": {"name": "Paul McCartney"}}]

    def split(self, query, names):
        from libwish import want
        http = FakeHttp(names)
        throttle = type("T", (), {"wait": lambda self: 0})()
        with mock.patch("libwish.enrich._one_search", return_value=self.ROWS):
            return want.split(http, query, throttle=throttle), http

    def test_a_credited_artist_is_filed_under_the_lead_artist(self):
        found, http = self.split("Stevie Wonder Ebony and Ivory", ["Paul McCartney", "Stevie Wonder"])
        self.assertEqual(found, ("Paul McCartney", "Ebony And Ivory"))
        self.assertEqual(http.calls, ["https://api.deezer.com/track/7"])

    def test_an_artist_the_track_does_not_credit_is_refused(self):
        from libwish import want
        with self.assertRaises(want.Unmatched):
            self.split("Stevie Wonder Ebony and Ivory", ["Paul McCartney", "Michael Jackson"])

    def test_a_title_that_is_not_an_end_of_the_query_asks_for_no_credits(self):
        from libwish import want
        http = FakeHttp(["Stevie Wonder"])
        with mock.patch("libwish.enrich._one_search", return_value=self.ROWS):
            with self.assertRaises(want.Unmatched):
                want.split(http, "Stevie Wonder Superstition")
        self.assertEqual(http.calls, [])


class Api(unittest.TestCase):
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

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows(self, sql):
        conn = self.svc.db()
        try:
            return [tuple(r) for r in conn.execute(sql).fetchall()]
        finally:
            conn.close()

    def test_a_query_becomes_a_queued_row_from_this_source(self):
        with mock.patch("libwish.enrich._one_search", return_value=ROWS):
            response = self.client.post("/api/want", json={"query": QUERY, "heard_at": 1796428000})
        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertEqual((body["artist"], body["title"], body["added"], body["status"]),
                         ("Fleetwood Mac", "You Make Loving Fun", True, "queued"))
        self.assertEqual(self.rows("SELECT artist, title, status FROM tracks"),
                         [("Fleetwood Mac", "You Make Loving Fun", "queued")])
        self.assertEqual(self.rows("SELECT source_id, loved_at FROM track_sources"),
                         [("song_search", 1796428000)])

    def test_artist_and_title_given_apart_ask_no_catalogue(self):
        with mock.patch("libwish.enrich._one_search",
                        side_effect=AssertionError("the catalogue was asked")):
            response = self.client.post(
                "/api/want", json={"artist": "Fleetwood Mac", "title": "You Make Loving Fun"})
        self.assertEqual(response.status_code, 201)

    def test_a_song_already_on_the_list_is_not_added_twice(self):
        song = {"artist": "Fleetwood Mac", "title": "You Make Loving Fun"}
        self.client.post("/api/want", json={**song, "heard_at": 1})
        again = self.client.post("/api/want", json={**song, "heard_at": 2})
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.get_json()["added"])
        self.assertEqual(len(self.rows("SELECT id FROM tracks")), 1)
        self.assertEqual(len(self.rows("SELECT track_id FROM track_sources")), 2,
                         "each hearing is its own source row")

    def test_an_unidentified_song_is_422_and_files_nothing(self):
        with mock.patch("libwish.enrich._one_search", return_value=ROWS[:1]):
            response = self.client.post("/api/want", json={"query": QUERY})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"], "unmatched")
        self.assertEqual(self.rows("SELECT id FROM tracks"), [])

    def test_a_catalogue_that_is_rate_limiting_is_503(self):
        from libwish.errors import RateLimited
        with mock.patch("libwish.enrich._one_search",
                        side_effect=RateLimited("deezer: quota", code="quota", provider_id="deezer")):
            response = self.client.post("/api/want", json={"query": QUERY})
        self.assertEqual(response.status_code, 503)

    def test_a_body_naming_no_song_is_400(self):
        for body in ({}, {"artist": "Fleetwood Mac"}, {"query": "  "}):
            self.assertEqual(self.client.post("/api/want", json=body).status_code, 400, body)
        self.assertEqual(self.client.post("/api/want", data="x").status_code, 400)


    # Unwanting: the same song, by the same artist and title, taken off the list.

    def test_an_unwanted_song_leaves_the_list(self):
        self.client.post("/api/want", json={"artist": "Fleetwood Mac", "title": "You Make Loving Fun"})
        response = self.client.post(
            "/api/unwant", json={"artist": "fleetwood mac", "title": "You Make  Loving Fun"})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body["removed"], body["status"]), (True, "queued"))
        self.assertEqual(self.rows("SELECT id FROM tracks"), [])
        self.assertEqual(self.rows("SELECT track_id FROM track_sources"), [])

    def test_unwanting_a_song_not_on_the_list_succeeds_quietly(self):
        response = self.client.post("/api/unwant", json={"artist": "Nobody", "title": "Nothing"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["removed"], False)

    def test_a_song_bought_owned_or_ignored_is_left_alone(self):
        for status in ("purchased", "owned", "ignored"):
            title = f"Song {status}"
            self.client.post("/api/want", json={"artist": "Someone", "title": title})
            conn = self.svc.db()
            try:
                conn.execute("UPDATE tracks SET status=? WHERE title=?", (status, title))
                conn.commit()
            finally:
                conn.close()
            response = self.client.post("/api/unwant", json={"artist": "Someone", "title": title})
            self.assertEqual(response.status_code, 200, status)
            self.assertEqual((response.get_json()["removed"], response.get_json()["status"]),
                             (False, status))
            self.assertEqual(self.rows(f"SELECT status FROM tracks WHERE title='{title}'"),
                             [(status,)])

    def test_a_song_another_source_still_wants_stays_queued(self):
        self.client.post("/api/want", json={"artist": "Fleetwood Mac", "title": "You Make Loving Fun"})
        conn = self.svc.db()
        try:
            conn.execute(
                "INSERT INTO track_sources(source_id, source_item_id, track_id, first_seen_at,"
                " last_seen_at) SELECT 'lastfm', 'x', id, 1, 1 FROM tracks")
            conn.commit()
        finally:
            conn.close()
        response = self.client.post(
            "/api/unwant", json={"artist": "Fleetwood Mac", "title": "You Make Loving Fun"})
        self.assertEqual(response.get_json()["removed"], False)
        self.assertEqual(self.rows("SELECT status FROM tracks"), [("queued",)])
        self.assertEqual(self.rows("SELECT source_id FROM track_sources"), [("lastfm",)])

    def test_unwant_needs_an_artist_and_a_title(self):
        for body in ({}, {"artist": "Fleetwood Mac"}, {"query": "Fleetwood Mac You Make Loving Fun"}):
            self.assertEqual(self.client.post("/api/unwant", json=body).status_code, 400, body)

if __name__ == "__main__":
    unittest.main()
