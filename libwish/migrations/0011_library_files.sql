-- What the audio files under the music directory say they are.
--
-- An index and nothing more: every row can be rebuilt by reading the file
-- again, and `size` and `mtime` are kept so a file that has not changed is
-- not opened a second time. `title_key` is the title with its version notes
-- stripped, as `identity.parse_title` reduces it, which is what a wanted
-- track is looked up by. A file whose tags name no artist or title has a
-- row with both keys NULL, so it is not read again on every pass.

CREATE TABLE library_files(
    path      TEXT PRIMARY KEY,
    size      INTEGER NOT NULL,
    mtime     INTEGER NOT NULL,
    artist    TEXT,
    title     TEXT,
    title_key TEXT
);
CREATE INDEX library_files_by_title ON library_files(title_key);
