-- What became of putting a wanted track in a shop's basket.
--
-- One row per track and shop, because the question it answers is "has this
-- been tried there", and a second attempt for the same pair would either add
-- the track twice or search a shop again for something it was already found
-- not to sell.
--
--   carted       the shop's own basket count rose by one after the add.
--   unconfirmed  the add was sent and the count did not move. Qobuz answers
--                success for an offer id it has never heard of, so its reply
--                is not evidence; a count that stays put usually means the
--                offer was in the basket already.
--   unavailable  nothing the shop listed was this song, or it sells no
--                download of it.
--
-- `detail` is the sentence a person would want: which version was taken, or
-- why nothing was.

CREATE TABLE cart_adds(
    track_id       INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    store          TEXT    NOT NULL,
    state          TEXT    NOT NULL CHECK (state IN ('carted', 'unconfirmed', 'unavailable')),
    store_track_id TEXT,
    offer_id       TEXT,
    quality        TEXT,
    price          TEXT,
    detail         TEXT,
    at             INTEGER NOT NULL,
    PRIMARY KEY (track_id, store)
);
