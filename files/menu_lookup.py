# Part of lollypop-lyrics, same license as Lollypop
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

from gi.repository import Gdk, Gio, GLib, Gtk

import json
from re import search as search_re, sub
from unicodedata import combining, normalize

from lollypop.define import App
from lollypop.logger import Logger
from lollypop.utils import get_network_available

WIKIDATA = "https://www.wikidata.org/w/api.php?format=json&"
# Wikidata properties holding AllMusic ids
ARTIST_ID = "P1728"
ALBUM_ID = "P1729"

# (label, artist search, album search), %s is the escaped search text
SITES = [
    ("Wikipedia",
     "https://en.wikipedia.org/w/index.php?search=%s",
     "https://en.wikipedia.org/w/index.php?search=%s"),
    ("AllMusic",
     "https://www.allmusic.com/search/artists/%s",
     "https://www.allmusic.com/search/albums/%s"),
]


def strip_edition(name):
    """
        Remove trailing qualifiers: "Low (2017 Remaster) [Live]" => "Low"
        @param name as str
        @return str
    """
    stripped = sub(r"(\s*(\([^()]*\)|\[[^\[\]]*\]))+\s*$", "", name)
    return stripped or name


def simplify(name):
    """
        Simplify name for comparison: "The Björk & Co." => "bjork and co"
        @param name as str
        @return str
    """
    name = normalize("NFKD", name.casefold().replace("&", " and "))
    name = "".join(c for c in name if not combining(c))
    name = " ".join(sub(r"[^\w]+", " ", sub(r"['’]", "", name)).split())
    return sub(r"^the ", "", name)


def get_page_uri(wikipedia, artist, album, load):
    """
        Get AllMusic/Wikipedia page from Wikidata, only for an exact name match
        @param wikipedia as bool, AllMusic if False
        @param artist as str
        @param album as str/None
        @param load as function(uri) returning decoded JSON
        @return str/None
    """
    if album is None:
        (prop, kind, name, search) = (ARTIST_ID, "artist", artist, artist)
    else:
        name = strip_edition(album)
        (prop, kind, search) = (ALBUM_ID, "album", "%s %s" % (name, artist))
    # ":" and quotes are search operators
    search = sub(r"[\":]", " ", search)
    if not wikipedia:
        search += " haswbstatement:%s" % prop
    query = GLib.uri_escape_string(search, None, False)
    result = load(WIKIDATA + "action=query&list=search&srlimit=10&srsearch=" +
                  query)
    ids = [item["title"] for item in result["query"]["search"]]
    if not ids:
        return None
    result = load(WIKIDATA + "action=wbgetentities&languages=en%7Cmul" +
                  "&props=labels%7Caliases%7Cdescriptions%7Cclaims" +
                  "%7Csitelinks&sitefilter=enwiki&ids=" +
                  "%7C".join(ids))
    # Best label match first, then aliases
    for key in ["labels", "aliases"]:
        for entity_id in ids:
            entity = result["entities"][entity_id]
            names = []
            for value in entity.get(key, {}).values():
                names += value if isinstance(value, list) else [value]
            if simplify(name) not in [simplify(n["value"]) for n in names]:
                continue
            if album is not None:
                # "1971 studio album by David Bowie"
                description = entity.get("descriptions", {}).get("en", {})
                words = " %s " % simplify(description.get("value", ""))
                if " %s " % simplify(artist) not in words:
                    continue
                # Not the song with the same name
                if wikipedia and not search_re(r" (album|ep|soundtrack) ",
                                               words):
                    continue
            if wikipedia:
                title = entity.get("sitelinks", {}).get("enwiki", {}).get(
                    "title")
                if title:
                    return "https://en.wikipedia.org/wiki/%s" % (
                        GLib.uri_escape_string(title.replace(" ", "_"),
                                               None, False))
                continue
            for claim in entity.get("claims", {}).get(prop, []):
                value = claim["mainsnak"].get("datavalue", {}).get("value")
                if value and claim["rank"] != "deprecated":
                    uri = "https://www.allmusic.com/%s/%s" % (kind, value)
                    # Open artists on their discography tab
                    return uri + "#discography" if album is None else uri
    return None


class LookupMenu(Gio.Menu):
    """
        Search artist or album on web sites, opens the browser
    """

    def __init__(self, artist, album=None):
        """
            Init menu
            @param artist as str
            @param album as str/None
        """
        Gio.Menu.__init__(self)
        search = artist
        if album is not None:
            search = "%s %s" % (artist, strip_edition(album))
        # A slash would split the path in AllMusic addresses (AC/DC)
        search = " ".join(search.replace("/", " ").split())
        if not search:
            return
        action = Gio.SimpleAction.new("lookup_action",
                                      GLib.VariantType.new("s"))
        action.connect("activate", self.__on_activate, artist, album)
        App().add_action(action)
        escaped = GLib.uri_escape_string(search, None, False)
        for (label, artist_uri, album_uri) in SITES:
            uri = (artist_uri if album is None else album_uri) % escaped
            menu_item = Gio.MenuItem.new(label, None)
            menu_item.set_action_and_target_value("app.lookup_action",
                                                  GLib.Variant("s", uri))
            menu_item.set_attribute_value("close", GLib.Variant("b", True))
            self.append_item(menu_item)

    def __on_activate(self, action, variant, artist, album):
        """
            Open address in browser
            @param action as Gio.SimpleAction
            @param variant as GLib.Variant
            @param artist as str
            @param album as str/None
        """
        uri = variant.get_string()
        # Wikipedia search already opens the article for artists
        if artist and (album is not None or "allmusic.com" in uri) and\
                get_network_available("WIKIPEDIA"):
            App().task_helper.run(self.__get_direct_uri, uri, artist, album,
                                  callback=(self.__show_uri,))
        else:
            self.__show_uri(uri)

    def __get_direct_uri(self, uri, artist, album):
        """
            Get exact page, search page if not found (thread)
            @param uri as str
            @param artist as str
            @param album as str/None
            @return str
        """
        # Do not keep user waiting if Wikidata is slow
        cancellable = Gio.Cancellable()
        timeout_id = GLib.timeout_add(5000, cancellable.cancel)

        def load(uri):
            (status, data) = App().task_helper.load_uri_content_sync(
                uri, cancellable)
            return json.loads(data.decode("utf-8"))

        try:
            return get_page_uri("wikipedia.org" in uri,
                                artist, album, load) or uri
        except Exception as e:
            Logger.warning("LookupMenu::__get_direct_uri(): %s", e)
        finally:
            if not cancellable.is_cancelled():
                GLib.source_remove(timeout_id)
        return uri

    def __show_uri(self, uri):
        """
            Open address in browser
            @param uri as str
        """
        Gtk.show_uri_on_window(App().window, uri, Gdk.CURRENT_TIME)
