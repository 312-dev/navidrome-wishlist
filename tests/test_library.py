"""Telling a wanted song from one already filed in the music directory.

The cost of a wrong yes is a song that never gets offered; the cost of a wrong
no is a song bought twice. Both directions are pinned.
"""

from __future__ import annotations

import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from libwish import library


def a_flac(path: Path, **comments: str) -> None:
    """A FLAC file's head: stream info, a padding block, then the comments.

    No audio follows, which nothing here reads. The padding block is there
    because real files put other blocks ahead of the comments.
    """
    def block(kind: int, body: bytes, last: bool = False) -> bytes:
        return bytes([kind | (0x80 if last else 0)]) + len(body).to_bytes(3, "big") + body
    vendor = b"reference libFLAC"
    body = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(comments))
    for key, value in comments.items():
        entry = f"{key}={value}".encode()
        body += struct.pack("<I", len(entry)) + entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC" + block(0, bytes(34)) + block(1, bytes(64)) + block(4, body, True))


class ReadingAFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_artist_and_title_come_from_the_comment_block(self):
        a_flac(self.tmp / "x.flac", ALBUM="Mule", artist="Orville Peck", TITLE="Already Gone")
        self.assertEqual(library.flac_tags(self.tmp / "x.flac"), ("Orville Peck", "Already Gone"))

    def test_a_file_that_names_no_title_identifies_nothing(self):
        a_flac(self.tmp / "x.flac", ARTIST="Orville Peck")
        self.assertIsNone(library.flac_tags(self.tmp / "x.flac"))

    def test_something_that_is_not_flac_identifies_nothing(self):
        (self.tmp / "x.flac").write_bytes(b"ID3\x04 not a flac at all")
        self.assertIsNone(library.flac_tags(self.tmp / "x.flac"))


class WhatCountsAsOwned(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.music = self.tmp / "music"
        for key, value in {
            "LW_CONFIG_DIR": str(self.tmp), "LW_MUSIC_DIR": str(self.music),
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

    def have(self, artist, title, name="a.flac"):
        a_flac(self.music / name, ARTIST=artist, TITLE=title)
        library.refresh(self.svc, force=True)

    def owned(self, artist, title):
        return library.owned_file(self.svc, artist, title) is not None

    def test_the_song_under_any_filename(self):
        self.have("Steve Lacy", "Hate CD", "07. whatever it was called.flac")
        self.assertTrue(self.owned("Steve Lacy", "Hate CD"))

    def test_the_single_version_or_a_remaster_is_the_song(self):
        self.have("The Mamas & The Papas", "California Dreamin' (Single Version)")
        self.have("Fleetwood Mac", "Sara (2015 Remaster)", "b.flac")
        self.assertTrue(self.owned("The Mamas & the Papas", "California Dreamin'"))
        self.assertTrue(self.owned("Fleetwood Mac", "Sara"))

    def test_a_live_cut_is_not_the_song(self):
        self.have("Howie Day", "She Says (Live)")
        self.assertFalse(self.owned("Howie Day", "She Says"))

    def test_another_acts_song_of_the_same_name_is_not_the_song(self):
        self.have("Eagles", "Already Gone (2013 Remaster)")
        self.assertFalse(self.owned("Orville Peck", "Already Gone"))

    def test_a_file_removed_stops_counting(self):
        self.have("Steve Lacy", "Hate CD")
        (self.music / "a.flac").unlink()
        library.refresh(self.svc, force=True)
        self.assertFalse(self.owned("Steve Lacy", "Hate CD"))

    def run_jobs(self):
        while (job := self.svc.jobs._take()) is not None:
            self.svc.jobs._run_one(job)

    def status(self, track_id):
        return self.svc.tracks.get(track_id)["status"]

    def test_a_song_asked_for_that_is_already_filed_leaves_the_queue(self):
        self.have("Steve Lacy", "Hate CD")
        mine = self.client.post("/api/want", json={"artist": "Steve Lacy", "title": "Hate CD"}).get_json()["id"]
        other = self.client.post("/api/want", json={"artist": "Clairo", "title": "Bags"}).get_json()["id"]
        self.run_jobs()
        self.assertEqual((self.status(mine), self.status(other)), ("owned", "queued"))

    def test_reconciling_catches_a_file_added_after_the_song_was_listed(self):
        mine = self.client.post("/api/want", json={"artist": "Steve Lacy", "title": "Hate CD"}).get_json()["id"]
        self.run_jobs()
        self.assertEqual(self.status(mine), "queued")
        self.have("Steve Lacy", "Hate CD")
        self.assertEqual(self.client.post("/api/library/reconcile").status_code, 202)
        self.run_jobs()
        self.assertEqual(self.status(mine), "owned")


if __name__ == "__main__":
    unittest.main()
