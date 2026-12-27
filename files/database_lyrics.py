# Copyright (c) 2014-2021 Cedric Bellegarde <cedric.bellegarde@adishatz.org>
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import sqlite3
from threading import Lock
from time import time

from lollypop.sqlcursor import SqlCursor
from lollypop.define import LOLLYPOP_DATA_PATH
from lollypop.utils import noaccents
from lollypop.logger import Logger


class LyricsSource:
    """
        Where lyrics came from
    """
    NONE = "none"          # Searched, nothing found (negative cache)
    TAGS = "tags"
    LRC_FILE = "lrc-file"  # One shot import of a legacy sidecar .lrc file
    FILE_CACHE = "file-cache"  # Import of legacy ~/.local/share/lollypop/lyrics
    LRCLIB = "lrclib"
    WEB = "web"            # Bing/Genius/MetroLyrics scraping
    USER = "user"


class LyricsDatabase:
    """
        SQLite store for plain and time synced lyrics
        Lives next to lollypop.db / history.db
    """
    DB_PATH = "%s/lyrics.db" % LOLLYPOP_DATA_PATH
    # Retry a negative lookup after this many seconds
    NOT_FOUND_TTL = 7 * 24 * 3600
    # Shared by all instances: SqlCursor commits under this lock
    thread_lock = Lock()

    __SCHEMA = [
        """CREATE TABLE IF NOT EXISTS lyrics (
                id INTEGER PRIMARY KEY,
                key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT NOT NULL,
                duration INT NOT NULL DEFAULT 0,
                uri TEXT,
                plain TEXT,
                synced INT NOT NULL DEFAULT 0,
                source TEXT NOT NULL,
                mtime INT NOT NULL,
                synced_checked INT NOT NULL DEFAULT 0,
                offset_ms INT NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS lines (
                lyrics_id INT NOT NULL,
                idx INT NOT NULL,
                time_ms INT NOT NULL,
                text TEXT NOT NULL,
                PRIMARY KEY (lyrics_id, idx))""",
        "CREATE INDEX IF NOT EXISTS idx_lyrics_uri ON lyrics(uri)",
    ]
    __VERSION = 3
    # Re-ask synced sources for plain-only lyrics after this many seconds
    SYNCED_CHECK_TTL = 30 * 24 * 3600

    def __init__(self):
        """
            Init database, create schema if needed
        """
        try:
            with SqlCursor(self, True) as sql:
                for statement in self.__SCHEMA:
                    sql.execute(statement)
                version = sql.execute("PRAGMA user_version").fetchone()[0]
                columns = [row[1] for row in sql.execute(
                    "PRAGMA table_info(lyrics)")]
                if version < 2 and "synced_checked" not in columns:
                    sql.execute("ALTER TABLE lyrics ADD COLUMN\
                                 synced_checked INT NOT NULL DEFAULT 0")
                if version < 3 and "offset_ms" not in columns:
                    sql.execute("ALTER TABLE lyrics ADD COLUMN\
                                 offset_ms INT NOT NULL DEFAULT 0")
                sql.execute("PRAGMA user_version = %d" % self.__VERSION)
        except Exception as e:
            Logger.error("LyricsDatabase::__init__(): %s", e)

    @staticmethod
    def get_key(track):
        """
            Stable key for a track, survives rescans and file moves
            @param track as Track
            @return str
        """
        artists = track.artists or track.album_artists or [""]
        return "\x1f".join(noaccents(v.strip()) for v in
                           (artists[0], track.album.name or "",
                            track.name or ""))

    def get(self, track):
        """
            Get lyrics for track
            @param track as Track
            @return dict or None
                {"plain": str, "lines": [(time_ms, text)], "source": str}
                lines empty if not synced; source NONE = known missing
        """
        key = self.get_key(track)
        with SqlCursor(self) as sql:
            row = sql.execute("SELECT id, plain, synced, source, mtime,\
                                      offset_ms\
                               FROM lyrics WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            (lyrics_id, plain, synced, source, mtime, offset) = row
            if source == LyricsSource.NONE and\
                    time() - mtime > self.NOT_FOUND_TTL:
                return None
            lines = []
            if synced:
                lines = sql.execute("SELECT time_ms, text FROM lines\
                                     WHERE lyrics_id=? ORDER BY idx",
                                    (lyrics_id,)).fetchall()
            return {"plain": plain or "", "lines": lines, "source": source,
                    "offset": offset}

    def set(self, track, source, plain="", lines=None):
        """
            Store lyrics for track, replacing existing ones
            @param track as Track
            @param source as LyricsSource
            @param plain as str
            @param lines as [(time_ms as int, text as str)] or None
        """
        lines = sorted(lines or [], key=lambda l: l[0])
        if not plain and lines:
            plain = "\n".join(text for (_t, text) in lines)
        key = self.get_key(track)
        artists = track.artists or track.album_artists or [""]
        with SqlCursor(self, True) as sql:
            self.__delete(sql, key)
            result = sql.execute(
                "INSERT INTO lyrics (key, title, artist, album, duration,\
                                     uri, plain, synced, source, mtime)\
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, track.name or "", artists[0], track.album.name or "",
                 (track.duration or 0) // 1000, track.uri, plain,
                 int(bool(lines)), source, int(time())))
            lyrics_id = result.lastrowid
            sql.executemany("INSERT INTO lines (lyrics_id, idx, time_ms, text)\
                             VALUES (?, ?, ?, ?)",
                            [(lyrics_id, i, t, text)
                             for (i, (t, text)) in enumerate(lines)])

    def set_offset(self, track, offset):
        """
            Set timing offset for track's synced lyrics
            @param track as Track
            @param offset as int (ms, positive = lyrics shown earlier)
        """
        with SqlCursor(self, True) as sql:
            sql.execute("UPDATE lyrics SET offset_ms=? WHERE key=?",
                        (int(offset), self.get_key(track)))

    def needs_synced_check(self, track):
        """
            True if plain-only lyrics should be looked up on synced sources
            @param track as Track
            @return bool
        """
        with SqlCursor(self) as sql:
            row = sql.execute("SELECT synced, synced_checked FROM lyrics\
                               WHERE key=?",
                              (self.get_key(track),)).fetchone()
            if row is None or row[0]:
                return False
            return time() - row[1] > self.SYNCED_CHECK_TTL

    def set_synced_checked(self, track):
        """
            Remember synced sources were queried for track
            @param track as Track
        """
        with SqlCursor(self, True) as sql:
            sql.execute("UPDATE lyrics SET synced_checked=? WHERE key=?",
                        (int(time()), self.get_key(track)))

    def set_not_found(self, track):
        """
            Remember that no lyrics exist (avoids hitting the web each play)
            @param track as Track
        """
        self.set(track, LyricsSource.NONE)

    def remove(self, track):
        """
            Remove lyrics for track
            @param track as Track
        """
        with SqlCursor(self, True) as sql:
            self.__delete(sql, self.get_key(track))

    def __delete(self, sql, key):
        """
            Delete entry and its lines
            @param sql as sqlite3.Connection
            @param key as str
        """
        sql.execute("DELETE FROM lines WHERE lyrics_id IN\
                     (SELECT id FROM lyrics WHERE key=?)", (key,))
        sql.execute("DELETE FROM lyrics WHERE key=?", (key,))

    def get_cursor(self):
        """
            Return a new sqlite cursor
        """
        try:
            return sqlite3.connect(self.DB_PATH, timeout=600.0)
        except Exception:
            exit(-1)
