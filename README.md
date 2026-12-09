# Navidrome Wishlist

Turn the tracks you loved on a streaming service into music you actually own.

You find things on Spotify, Apple Music or whatever you listen through. Those
plays scrobble to Last.fm or ListenBrainz, and the ones you loved sit there as
a list nobody acts on. This watches that list, works out which of them are
missing from your own library, and gives you one page of tracks to go and buy.
When you buy one it fetches the file you paid for and files it where your
music server will find it.

That is the whole idea. Streaming pays fractions of a cent and owns the
catalogue it rents you; buying a record pays the artist properly and leaves you
with a file that keeps working when a licence lapses. Most people who would
rather buy simply lose track of what they meant to buy. This is the list.

| Wanted | Owned |
|---|---|
| [![The want list](docs/screenshots/wanted.png)](docs/screenshots/wanted.png) | [![What has landed](docs/screenshots/owned.png)](docs/screenshots/owned.png) |
| Everything loved and still missing, newest first. Group by artist instead when the question is what to buy rather than what arrived. | The same rows once the file has landed, each stamped with the shop it came from and the day it arrived. |

## What it does

- **Watches what you loved.** Last.fm and ListenBrainz, polled on a timer.
  Faster while a browser is open on the page, slower when nobody is watching.
- **Takes a song you name.** `POST /api/want` puts one song on the list at
  once, for anything that can make a request: a phone app forwarding what a
  song recogniser heard, a shortcut, a script. Send `artist` and `title`, or
  one undivided `query` such as `Fleetwood Mac You Make Loving Fun`, which is
  split against Deezer and believed only when a result is exactly that string.
  One it cannot place is answered 422 and nothing is filed.
- **Takes it back off.** `POST /api/unwant` with the same `artist` and
  `title` means you no longer want the song. A track that is only queued and
  that no polled source still lists is deleted; one already bought, owned or
  ignored is left as it is. Sending it for a song not on the list succeeds and
  changes nothing, so a caller can retry it safely. A song a shop's basket
  already holds stays in that basket.
- **Puts it in the basket, if you ask.** With `LW_STORE_QOBUZ_AUTO_CART` on,
  a song named that way is also looked up in the Qobuz shop and added to your
  basket at the best quality sold, so buying it is a checkout and not a
  search. Covers, live cuts and karaoke versions are passed over; a remaster
  is taken only when no plain version is listed, and a duet the shop files
  under one of its two acts is taken as the duet. An add counts only if the
  basket's own count rose. Loves read from Last.fm or ListenBrainz are never
  added. `POST /api/cart/<id>?store=qobuz` does the same for one track
  already on the list.
- **Skips what you already have.** A wanted track is checked against the
  tags of the files in your music directory, and one you already have is
  filed under Owned and never offered or put in a basket. A remaster or the
  single version counts as having the song; a live cut does not.
  `POST /api/library/reconcile` checks the whole list again, for files you
  added by hand since.
- **Shows you where to buy it.** Bandcamp and Qobuz. Where more than one sells
  a track, you pick; it never chooses a shop for you.
- **Files what you bought.** Tell it you bought something and it finds that
  purchase in your account, verifies the file is what it claims to be, and
  writes it into your library. Then it asks your music server to rescan.
- **Sweeps every shop at once.** One button reads your whole purchase history
  from every shop in parallel and files everything on the list it recognises,
  so buying five records in one go does not mean marking off five records one
  at a time. The same sweep runs on a timer: every 15 minutes, and every 30
  seconds for the 15 minutes after you follow a buy link, so a record bought
  from the list is usually filed before you are back.

  It also takes in what is on no list at all, since the want list is not the
  whole of what anyone buys. Only purchases newer than the last one already
  filed at that shop, so switching it on does not drag in years of buying, and
  never one you have ignored.
- **Takes a file from a shop it cannot read.** iTunes sells you an m4a and
  keeps no history worth reading, so hand over the file instead: drop it on the
  page, or use Add files. It is identified from its own tags, filed into the
  library under the same layout as everything else, and then enriched from the
  same places every other row is, so it ends up describing itself the same way.
  A track already on the want list turns owned rather than becoming a second
  copy of itself.

  Apple sells a file with no artwork in it, so the sleeve is fetched separately
  and written in beside the audio, where a music server looks. Apple's own
  catalogue is asked first, by the release id the file carries, because that
  asks nobody to match anything. Failing that it will take a Deezer album, but
  only one whose artist and title both agree: asked for a record Deezer does
  not carry, it offers a different one by the same artist, and a confidently
  wrong sleeve is worse than an empty square.
- **Refuses when it is not sure.** A download only happens when the purchase
  matches the track you wanted, on artist, title and length. Anything short of
  that is shown to you with the candidate it rejected and the score it gave,
  and nothing is downloaded. From there you can override the score, or point
  at the exact purchase in your account yourself; either way the record says
  it was your call, not the matcher's.

  The sweep bends that in one place, because there is nobody standing there to
  ask. A purchase that is the same song in a different mastering is filed, but
  only where it is the only purchase that track could be and the only track
  that purchase could be. Anything less certain than that is left alone and
  reported.

It buys nothing on your behalf and it takes no payment details. The furthest
it goes is the basket, and only where you have switched that on. You buy the
record, in your own browser, from the shop. This finds it afterwards.

## What it is not

Not a downloader. Every file it fetches is one already sitting in your own
purchase history, retrieved with your own logged-in session. Point it at an
account and it can only ever see what that account bought. The one file it does
not fetch is the one you hand it, which it can only file where you put it.

## Running it

```
pip install .
LW_CONFIG_DIR=/path/to/config LW_MUSIC_DIR=/path/to/library python -m libwish serve
```

Or with Docker, which mounts the database at `/config` and your library at
`/music`:

```
docker compose up -d --build
```

Then open it, connect a source, and the list fills in.

### Configuration

Everything is an environment variable, all namespaced `LW_`.

| Variable | Meaning | Default |
|---|---|---|
| `LW_CONFIG_DIR` | Database, cookie jars and the cover cache. | `/config` |
| `LW_MUSIC_DIR` | Your library. Downloads land here. | `/music` |
| `LW_DB_PATH` | Database file, if you want it outside the config directory. | `$LW_CONFIG_DIR/library-wishlist.db` |
| `LW_HOST` / `LW_PORT` | What to listen on. | `0.0.0.0:8080` |
| `LW_POLL_HOT_SECONDS` | How often to check sources while someone is watching. | `30` |
| `LW_POLL_COLD_SECONDS` | How often when nobody is. | `600` |
| `LW_SWEEP_COLD_SECONDS` | How often every shop's purchases are swept without the button. `0` leaves only the button. | `900` |
| `LW_SWEEP_HOT_SECONDS` | How often in the window after a buy link is followed. | `30` |
| `LW_SWEEP_HOT_WINDOW_SECONDS` | How long that window lasts. | `900` |
| `LW_SESSION_DEAD_NTFY_URL` | An ntfy topic address told, once, when a shop's browser session stops working. Unset, nothing is sent. | unset |
| `LW_STORE_QOBUZ_RELOGIN_CMD` | A command run when the Qobuz session is found dead. It prints a Cookie header for a new one. Unset, a dead session waits for the browser extension. | unset |
| `LW_STORE_QOBUZ_AUTO_CART` | Add a song named through `POST /api/want` to the Qobuz basket. Needs the signed-in session. | off |
| `LW_LOG_LEVEL` / `LW_LOG_JSON` | Logging. | `INFO`, off |

Sources and stores take their own settings under `LW_SOURCE_<ID>_*` and
`LW_STORE_<ID>_*`, so `LW_SOURCE_LASTFM_API_KEY` and `LW_SOURCE_LASTFM_USER`
configure the Last.fm source and nothing else can read them.

### Connecting a shop

Bandcamp needs nothing to search and link. Qobuz needs a logged-in session,
because the pages listing what you own are only served to a signed-in browser.

`cookie_broker.py` is how a session gets there without one. A browser extension
posts your cookie jar to `/auth/ingest` once, protected by
`COOKIE_BROKER_TOKEN`, and from then on this process owns keeping it alive: it
absorbs the rotation the site performs on every request it makes, and probes on
a timer so an idle session never ages out. Set `LW_STORE_QOBUZ_JAR_PATH` to
point at an existing jar file if you already have one.

A session still ends eventually, and the extension can only replace it while a
browser somewhere is signed in. `LW_STORE_QOBUZ_RELOGIN_CMD` names a command to
run instead: `tools/qobuz_relogin.py` signs in through an installed Chrome with
a login read from a file you keep, and prints the session it gets. That file is
your Qobuz password at rest on the machine, so it is a choice, not a default.
It is run when the keeper's probe finds the session dead, and when a purchase
sweep does, whichever comes first, but never twice within half an hour.

The ingest endpoint only exists when `COOKIE_BROKER_TOKEN` is set. It accepts
live credentials, so it should not be reachable at all unless you meant it to
be.

To connect it, set that token, then install
[Cookie Broker](https://github.com/312-dev/cookie-broker), open its options and
type this app's address. It reads what this app publishes about itself:

```
GET /.well-known/cookie-broker.json
```

```json
{
  "protocol": 1,
  "id": "library-wishlist",
  "name": "Library Wishlist",
  "receiver": { "ingest": "/auth/ingest/{site}", "status": "/auth/status/{site}", "auth": "bearer" },
  "sites": [
    {
      "id": "qobuz",
      "label": "Qobuz",
      "cookieUrl": "https://www.qobuz.com/",
      "cookieDomain": "qobuz.com",
      "requiredCookie": "qobuz-session",
      "signInUrl": "https://www.qobuz.com/signin"
    }
  ]
}
```

That document is generated from `COOKIE_SITES` in `libwish/web/app.py`, and
lists only the shops this process actually has a session keeper for, so it
cannot advertise a shop it would then fail to receive. It is served only when
the token is set, because otherwise it would be describing an endpoint that
does not exist. Your browser asks you about each site by name before anything
is read.

The extension is a general one and this is the only thing tying the two
together. Nothing about it is specific to this app: the format is
`docs/PROTOCOL.md` in that repo, and any application that wants a browser
session can publish the same document.

## Install it on a phone

It ships a manifest and a service worker, so Chrome on Android offers to
install it and it opens without browser chrome.

**That needs HTTPS.** Service workers are refused over plain `http://` to
anything but `localhost`, and without one no browser offers to install. Over
`http://box.local:8080` this is a website and nothing more, which works fine,
it just is not installable. Put it behind whatever already terminates TLS on
your network and the option appears.

Offline it shows its own page saying the server is unreachable. It does not
cache the list: what a wishlist says changes while you are looking at it, and a
stale answer to "do I own this" is worse than no answer.

## Before you expose it

The `/api/*` routes have no authentication. It binds `0.0.0.0` by default,
which is right behind a tailnet or a reverse proxy that authenticates for it,
and wrong on an open port.

## Design notes

`docs/` carries the architecture documents this was built from: the identity
and matching rules, the provider contracts, the runtime, and the design. They
describe why the matcher refuses what it refuses, which is the part worth
reading if you plan to trust it with your money.

## Licence

AGPL-3.0-or-later. See `LICENSE`. Running a modified copy as a network service
means publishing your changes.
