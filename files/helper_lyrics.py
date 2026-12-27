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

from gi.repository import Gio, GLib

import json
import re
from bisect import bisect_right
from hashlib import md5

from lollypop.logger import Logger
from lollypop.helper_task import TaskHelper
from lollypop.utils import escape, get_network_available
from lollypop.define import App, StorageType, LYRICS_PATH
from lollypop.database_lyrics import LyricsDatabase, LyricsSource


# [mm:ss], [mm:ss.xx], [mm:ss.xxx], [mm:ss:xx]
_LRC_TIME = re.compile(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE)
# Enhanced LRC word timestamps: <mm:ss.xx>
_LRC_WORD = re.compile(r"<\d+:\d{1,2}(?:[.:]\d{1,3})?>")


def parse_lrc(content):
    """
        Parse LRC text into sorted timed lines
        Handles several timestamps per line, [offset:], word timestamps
        @param content as str
        @return [(time_ms as int, text as str)]
    """
    lines = []
    offset = 0
    match = _LRC_OFFSET.search(content)
    if match is not None:
        offset = int(match.group(1))
    for raw in content.splitlines():
        stamps = []
        pos = 0
        while True:
            m = _LRC_TIME.match(raw, pos)
            if m is None:
                break
            (minutes, seconds, fraction) = m.groups()
            fraction = (fraction or "0").ljust(3, "0")[:3]
            stamps.append(int(minutes) * 60000 + int(seconds) * 1000 +
                          int(fraction))
            pos = m.end()
        if not stamps:
            continue
        text = _LRC_WORD.sub("", raw[pos:]).strip()
        for stamp in stamps:
            # A positive offset means lyrics show up sooner
            lines.append((max(0, stamp - offset), text))
    lines.sort(key=lambda l: l[0])
    return lines


class LyricsHelper:
    """
        Lyrics loader. Everything ends up in lyrics.db:
        1) lyrics.db
        2) one shot import: tags, sidecar .lrc, old lyrics/ file cache
        3) web: LRCLIB (synced), then Bing/Genius/MetroLyrics (plain)
    """

    __FILTERS = ["[explicit]", "(explicit)"]
    __LRCLIB = "https://lrclib.net/api"

    def __init__(self):
        """
            Init helper
        """
        self.__db = LyricsDatabase()
        self.__lines = []
        self.__times = []
        self.__plain = ""
        self.__source = None
        self.__offset = 0
        self.__generation = 0
        self.__cancellable = Gio.Cancellable.new()

    def load(self, track, callback):
        """
            Load lyrics for track, calls callback(track) on main loop
            when lyrics are available (or definitively missing)
            @param track as Track
            @param callback as function
        """
        self.cancel()
        self.__cancellable = Gio.Cancellable.new()
        self.__generation += 1
        self.__set(None)
        App().task_helper.run(self.__load_local, track,
                              callback=(self.__on_local_loaded, track,
                                        callback, self.__generation))

    def recheck(self, track, callback):
        """
            Force a new search for track, calls callback(track) when done
            Lyrics from the web are only replaced if synced ones are found,
            so a failed search never loses them
            Lyrics saved by user are never replaced
            @param track as Track
            @param callback as function
        """
        current = self.__db.get(track)
        if current is None or current["source"] in (
                LyricsSource.NONE, LyricsSource.TAGS,
                LyricsSource.LRC_FILE, LyricsSource.FILE_CACHE):
            # Nothing to lose: local sources are imported again
            self.__db.remove(track)
            self.load(track, callback)
            return
        self.cancel()
        self.__cancellable = Gio.Cancellable.new()
        self.__generation += 1
        self.__set(current)
        if current["source"] == LyricsSource.USER or\
                not get_network_available("LRCLIB"):
            callback(track)
            return
        self.__download_lrclib(self.__get_query(track, False),
                               self.__on_recheck, track, current,
                               callback, self.__generation)

    def save(self, track, plain="", lines=None, source=LyricsSource.USER):
        """
            Save lyrics for track
            @param track as Track
            @param plain as str
            @param lines as [(int, str)]
            @param source as LyricsSource
        """
        self.__db.set(track, source, plain, lines)

    def remove(self, track):
        """
            Forget lyrics for track (next load searches again)
            @param track as Track
        """
        self.__db.remove(track)

    def set_offset(self, track, offset):
        """
            Save timing offset for track
            @param track as Track
            @param offset as int (ms, positive = lyrics shown earlier)
        """
        self.__offset = int(offset)
        self.__db.set_offset(track, self.__offset)

    @property
    def offset(self):
        """
            Timing offset in ms (positive = lyrics shown earlier)
            @return int
        """
        return self.__offset

    def get_index_for_position(self, position):
        """
            Get current synced line index
            @param position as int (ms)
            @return int (-1 before first line)
        """
        return bisect_right(self.__times, position) - 1

    def cancel(self):
        """
            Cancel current loading
        """
        self.__cancellable.cancel()

    @property
    def lines(self):
        """
            Synced lines
            @return [(int, str)]
        """
        return self.__lines

    @property
    def plain(self):
        """
            Plain lyrics
            @return str
        """
        return self.__plain

    @property
    def source(self):
        """
            Lyrics source, None if loading/unavailable
            @return LyricsSource/None
        """
        return self.__source

    @property
    def available(self):
        """
            True if synced lyrics available
            @return bool
        """
        return len(self.__lines) != 0

############
# PRIVATE  #
############
    def __set(self, result):
        """
            Set current lyrics
            @param result as dict/None
        """
        if result is None:
            self.__lines = []
            self.__plain = ""
            self.__source = None
            self.__offset = 0
        else:
            self.__lines = [(t, text) for (t, text) in result["lines"]]
            self.__plain = result["plain"]
            self.__source = result["source"]
            self.__offset = result.get("offset", 0)
        self.__times = [t for (t, _text) in self.__lines]

    def __load_local(self, track):
        """
            Load lyrics from db, import from local legacy sources
            @param track as Track
            @return dict/None
            @thread safe
        """
        result = self.__db.get(track)
        if result is not None:
            return result
        if not track.storage_type & (StorageType.COLLECTION |
                                     StorageType.EXTERNAL):
            return None
        for (method, source) in ((self.__import_tags, LyricsSource.TAGS),
                                 (self.__import_lrc, LyricsSource.LRC_FILE),
                                 (self.__import_file_cache,
                                  LyricsSource.FILE_CACHE)):
            try:
                (plain, lines) = method(track)
            except Exception as e:
                Logger.warning("LyricsHelper::__load_local(): %s", e)
                continue
            if plain or lines:
                self.__db.set(track, source, plain, lines)
                return self.__db.get(track)
        return None

    def __import_tags(self, track):
        """
            Read lyrics from tags
            @param track as Track
            @return (str, [(int, str)])
        """
        from lollypop.tagreader import Discoverer, TagReader
        try:
            info = Discoverer().get_info(track.uri)
        except Exception:
            return ("", [])
        tags = info.get_tags()
        tagreader = TagReader()
        lines = [(timestamp, lyrics) for (lyrics, timestamp) in
                 tagreader.get_synced_lyrics(tags) or []]
        plain = tagreader.get_lyrics(tags) or ""
        # Some taggers write LRC into the plain lyrics tag
        if not lines and _LRC_TIME.search(plain):
            lines = parse_lrc(plain)
            plain = ""
        return (plain, lines)

    def __import_lrc(self, track):
        """
            Read a sidecar .lrc file (read only, never written)
            @param track as Track
            @return (str, [(int, str)])
        """
        uri_no_ext = ".".join(track.uri.split(".")[:-1])
        lrc_file = Gio.File.new_for_uri(uri_no_ext + ".lrc")
        if not lrc_file.query_exists():
            return ("", [])
        (status, content, _tag) = lrc_file.load_contents()
        if not status:
            return ("", [])
        return ("", parse_lrc(content.decode("utf-8", errors="replace")))

    def __import_file_cache(self, track):
        """
            Read lyrics from old InformationStore cache
            @param track as Track
            @return (str, [(int, str)])
        """
        name = track.name + track.album.name + ",".join(track.artists)
        encoded = md5(name.encode("utf-8")).hexdigest()
        f = Gio.File.new_for_path("%s/%s.txt" % (LYRICS_PATH, encoded))
        if not f.query_exists():
            return ("", [])
        (status, content, _tag) = f.load_contents()
        if not status:
            return ("", [])
        return (content.decode("utf-8", errors="replace"), [])

    def __on_local_loaded(self, result, track, callback, generation):
        """
            Use local result or search web
            @param result as dict/None
            @param track as Track
            @param callback as function
            @param generation as int
        """
        if generation != self.__generation:
            return
        if result is not None:
            self.__set(result)
            callback(track)
            # Plain lyrics only (tags, old cache, scrapers): try to upgrade
            # Never replace lyrics saved by user
            if not result["lines"] and\
                    result["source"] != LyricsSource.USER and\
                    get_network_available("LRCLIB") and\
                    self.__db.needs_synced_check(track):
                query = self.__get_query(track, False)
                self.__download_lrclib(query, self.__on_synced_upgrade,
                                       track, result["plain"], callback,
                                       generation)
            return
        methods = []
        if get_network_available("LRCLIB"):
            methods.append(self.__download_lrclib)
        if get_network_available("BING"):
            methods.append(self.__download_bing_lyrics)
        if get_network_available("GENIUS"):
            methods.append(self.__download_genius_lyrics)
        if get_network_available("METROLYRICS"):
            methods.append(self.__download_metro_lyrics)
        if not methods:
            # Do not cache: network may come back
            callback(track)
            return
        query = self.__get_query(track, False)
        self.__search_web(track, query, list(methods), methods,
                          callback, generation)

    def __get_query(self, track, filtered):
        """
            Get search terms for track
            @param track as Track
            @param filtered as bool
            @return (artist, title, album, duration in s)
        """
        title = track.name or ""
        if filtered:
            title = title.lower()
            for _filter in self.__FILTERS:
                title = title.replace(_filter, "")
            title = title.strip()
        if track.artists:
            artist = track.artists[0]
        elif track.album_artists:
            artist = track.album_artists[0]
        else:
            artist = ""
        return (artist, title, track.album.name or "",
                (track.duration or 0) // 1000)

    def __search_web(self, track, query, methods, all_methods,
                     callback, generation, filtered=False):
        """
            Try next web method
            @param track as Track
            @param query as (str, str, str, int)
            @param methods as [function]: remaining methods
            @param all_methods as [function]: for filtered retry
            @param callback as function
            @param generation as int
            @param filtered as bool
        """
        if generation != self.__generation or\
                self.__cancellable.is_cancelled():
            return
        if methods:
            method = methods.pop(0)
            method(query, self.__on_web_result, track, query, methods,
                   all_methods, callback, generation, filtered)
        elif not filtered and any(f in (track.name or "").lower()
                                  for f in self.__FILTERS):
            query = self.__get_query(track, True)
            self.__search_web(track, query, list(all_methods), all_methods,
                              callback, generation, True)
        else:
            self.__db.set_not_found(track)
            callback(track)

    def __on_web_result(self, plain, lines, source, track, query, methods,
                        all_methods, callback, generation, filtered):
        """
            Save web result or try next method
            @param plain as str
            @param lines as [(int, str)]
            @param source as LyricsSource
            @param track as Track
            @param query as (str, str, str, int)
            @param methods as [function]
            @param all_methods as [function]
            @param callback as function
            @param generation as int
            @param filtered as bool
        """
        if generation != self.__generation:
            return
        if plain or lines:
            self.__db.set(track, source, plain, lines)
            if self.__download_lrclib in all_methods:
                self.__db.set_synced_checked(track)
            self.__set(self.__db.get(track))
            callback(track)
        else:
            self.__search_web(track, query, methods, all_methods,
                              callback, generation, filtered)

    def __on_synced_upgrade(self, plain, lines, source, track, old_plain,
                            callback, generation):
        """
            Replace plain lyrics with synced ones if found
            @param plain as str
            @param lines as [(int, str)]
            @param source as LyricsSource
            @param track as Track
            @param old_plain as str
            @param callback as function
            @param generation as int
        """
        if lines:
            # Keep the existing plain text if LRCLIB has none
            self.__db.set(track, source, plain or old_plain, lines)
        self.__db.set_synced_checked(track)
        if lines and generation == self.__generation:
            self.__set(self.__db.get(track))
            callback(track)

    def __on_recheck(self, plain, lines, source, track, current,
                     callback, generation):
        """
            Store synced lyrics if they changed, else keep current ones
            @param plain as str
            @param lines as [(int, str)]
            @param source as LyricsSource
            @param track as Track
            @param current as dict
            @param callback as function
            @param generation as int
        """
        if generation != self.__generation:
            return
        # Unchanged: do not write, this would reset the timing offset
        if lines and lines != [tuple(line) for line in current["lines"]]:
            self.__db.set(track, source, plain or current["plain"], lines)
            self.__db.set_synced_checked(track)
            self.__set(self.__db.get(track))
        callback(track)

    def __download_lrclib(self, query, callback, *args):
        """
            Get lyrics from lrclib.net (synced lyrics database)
            @param query as (str, str, str, int)
            @param callback as function
        """
        (artist, title, album, duration) = query
        q = GLib.uri_escape_string
        uri = "%s/get?artist_name=%s&track_name=%s&album_name=%s" % (
            self.__LRCLIB, q(artist, None, False), q(title, None, False),
            q(album, None, False))
        if duration:
            uri += "&duration=%s" % duration
        App().task_helper.load_uri_content(
            uri, self.__cancellable, self.__on_lrclib_get,
            query, callback, *args)

    def __on_lrclib_get(self, uri, status, data, query, callback, *args):
        """
            Handle exact match, search if missing or without synced lyrics
            @param uri as str
            @param status as bool
            @param data as bytes
            @param query as (str, str, str, int)
            @param callback as function
        """
        result = self.__parse_lrclib(data) if status else None
        # Plain only match: another release may have synced lyrics
        if result is not None and (result[1] or result[0] == "♪"):
            callback(*result, LyricsSource.LRCLIB, *args)
            return
        if self.__cancellable.is_cancelled():
            return
        (artist, title, album, duration) = query
        q = GLib.uri_escape_string
        uri = "%s/search?artist_name=%s&track_name=%s" % (
            self.__LRCLIB, q(artist, None, False), q(title, None, False))
        App().task_helper.load_uri_content(
            uri, self.__cancellable, self.__on_lrclib_search,
            query, result, callback, *args)

    def __on_lrclib_search(self, uri, status, data, query, exact,
                           callback, *args):
        """
            Pick best search result: closest duration, synced first
            @param uri as str
            @param status as bool
            @param data as bytes
            @param query as (str, str, str, int)
            @param exact as (str, [(int, str)])/None: plain only exact match
            @param callback as function
        """
        best = None
        try:
            items = json.loads(data.decode("utf-8")) if status else []
            duration = query[3]
            candidates = []
            for item in items if isinstance(items, list) else []:
                delta = abs((item.get("duration") or 0) - duration)
                if duration and delta > 5:
                    continue
                candidates.append((not item.get("syncedLyrics"), delta, item))
            if candidates:
                candidates.sort(key=lambda c: (c[0], c[1]))
                best = self.__parse_lrclib(candidates[0][2])
        except Exception as e:
            Logger.warning("LyricsHelper::__on_lrclib_search(): %s", e)
        # Only synced lyrics are better than the exact match
        if exact is not None and (best is None or not best[1]):
            best = exact
        if best is None:
            callback("", [], LyricsSource.LRCLIB, *args)
        else:
            callback(*best, LyricsSource.LRCLIB, *args)

    def __parse_lrclib(self, data):
        """
            Parse lrclib JSON
            @param data as bytes/dict
            @return (str, [(int, str)]) or None
        """
        try:
            item = data if isinstance(data, dict) else\
                json.loads(data.decode("utf-8"))
            if not isinstance(item, dict) or "statusCode" in item:
                return None
            if item.get("instrumental"):
                return ("♪", [])
            lines = parse_lrc(item.get("syncedLyrics") or "")
            plain = item.get("plainLyrics") or ""
            if plain or lines:
                return (plain, lines)
        except Exception as e:
            Logger.warning("LyricsHelper::__parse_lrclib(): %s", e)
        return None

    def __download_bing_lyrics(self, query, callback, *args):
        """
            Download lyrics from bing
            @param query as (str, str, str, int)
            @param callback as function
        """
        (artist, title, album, duration) = query
        string = "%s %s" % (artist.lower(), title)
        uri = "https://www.bing.com/search?q=%s" % string
        self.__scrap(uri, "b_heroLyrics", "\n", callback, *args)

    def __download_metro_lyrics(self, query, callback, *args):
        """
            Download lyrics from metro lyrics
            @param query as (str, str, str, int)
            @param callback as function
        """
        (artist, title, album, duration) = query
        string = "%s-lyrics-%s" % (title, artist.lower())
        uri = "https://www.metrolyrics.com/%s.html" % string.replace(" ", "-")
        self.__scrap(uri, "lyrics-body", "", callback, *args)

    def __download_genius_lyrics(self, query, callback, *args):
        """
            Download lyrics from genius
            @param query as (str, str, str, int)
            @param callback as function
        """
        (artist, title, album, duration) = query
        string = escape("%s %s" % (artist, title),
                        ignore=["_", "-", " ", ".", "/"]).replace(".", "")
        string = string.replace("/", " ")
        uri = "https://genius.com/%s-lyrics" % string.replace(" ", "-")
        self.__scrap(uri, "Lyrics__Container-sc-1ynbvzw-6", "\n",
                     callback, *args)

    def __scrap(self, uri, cls, separator, callback, *args):
        """
            Load uri and extract div with class
            @param uri as str
            @param cls as str
            @param separator as str
            @param callback as function
        """
        helper = TaskHelper()
        helper.load_uri_content(uri, self.__cancellable,
                                self.__on_lyrics_downloaded,
                                cls, separator, callback, *args)

    def __on_lyrics_downloaded(self, uri, status, data, cls, separator,
                               callback, *args):
        """
            Search lyrics and pass to callback
            @param uri as str
            @param status as bool
            @param data as bytes
            @param cls as str
            @param separator as str
            @param callback as function
        """
        Logger.debug("LyricsHelper::__on_lyrics_downloaded(): %s", uri)
        lyrics = ""
        if status:
            try:
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(data, 'html.parser')
                lyrics = soup.find_all(
                    "div", class_=cls)[0].get_text(separator=separator)
            except Exception as e:
                Logger.warning("LyricsHelper::__on_lyrics_downloaded(): %s", e)
        callback(lyrics, [], LyricsSource.WEB, *args)
