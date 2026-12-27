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

from gi.repository import GLib

# Opens a new chat and sends the question (user must be signed in)
# https://info.mammouth.ai/docs/browser-search-shortcut/
ASK_URI = "https://mammouth.ai/app/a/default?type=web&q=%s"
# Longer questions are not sent by Mammouth
MAX_LENGTH = 1000

ASK_SONG = "Tell me about the song %s: the story behind it, the meaning of " +\
    "the lyrics, how it was recorded and other interesting facts."
ASK_LINE = "In the song %s, what is the story or meaning behind this line: " +\
    "\"%s\"? Explain references to people, places or events, and say so if " +\
    "it is only an interpretation."


def get_ask_uri(title, artists, album, line=None):
    """
        Get address asking Mammouth AI about a song or one of its lines
        @param title as str
        @param artists as [str]
        @param album as str
        @param line as str/None
        @return str
    """
    song = "\"%s\"" % title[:200]
    if artists:
        song += " by %s" % ", ".join(artists)[:200]
    if album:
        song += " (album \"%s\")" % album[:200]
    if line:
        question = ASK_LINE % (song, line[:200])
    else:
        question = ASK_SONG % song
    return ASK_URI % GLib.uri_escape_string(question[:MAX_LENGTH],
                                            None, False)
