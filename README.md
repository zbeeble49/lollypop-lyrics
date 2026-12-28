# lollypop-lyrics

Changes for the Lollypop music player (tested with Lollypop 1.4.48):

- **Years view** lists single years, newest first, instead of decades.
- **Lyrics view** (sidebar → *Lyrics*) shows Apple Music style synced lyrics:
  - album art gradient background, with the player controls on the left
  - active line white and slightly larger, other lines in a lighter/darker shade of
    the gradient's top left colour, crossfade and scroll
    between lines, click a line to seek
  - lyrics stored in `~/.local/share/lollypop/lyrics.db` (SQLite), never as `.lrc` files.
    The view imports once from tags, existing `.lrc` sidecars or the old lyrics
    cache, then fetches from LRCLIB (synced) or Bing/Genius (plain).
  - Lollypop's translate button is removed (textblob no longer translates)
  - right click on the lyrics → show lyrics earlier/later (saved per song),
    search again; the refresh button next to the song title does the same
  - the question mark next to the song title, or right click on a line → ask
    [Mammouth AI](https://mammouth.ai) about the song or that line. Opens a new chat in
    the browser and sends the question from your account (sign in first). The wording
    is in `helper_ask.py`.
  - lyrics saved by hand (source `user` in `lyrics.db`) are never replaced by a search
- **Fullscreen** (F11) shows the lyrics view with larger text and artwork instead
  of the artist picture. Esc or F11 leaves it, Space is play/pause. Pointer and
  close button hide after 3 seconds.
- **Look up**: artist and album menus can search English Wikipedia and AllMusic in
  the browser. Edition suffixes such as `(2015 Remaster)` are left out of the search.
  The album article or AllMusic page (artists: discography) opens directly if Wikidata
  knows it (the name is sent to wikidata.org), otherwise the site's search page. Turning Wikipedia off in
  Settings → Network disables the Wikidata request.
- **Open with…** starts the chosen application again (upstream bug with recent
  PyGObject versions).

> **AI notice:** This project was created with the help of AI (Claude Code by Anthropic).

## Screenshots

**Lyrics view**

![Lyrics view showing Daisy Bell, with synced lyrics and player controls](images/lollypop_lyrics.png)

**Fullscreen**

![Fullscreen lyrics view showing A Bird in a Gilded Cage](images/fullscreen_lyrics.png)

**Years view**

![Years view listing single years](images/lollypop_years.png)

## Setup

After installing, enable **Settings → Network → Lyrics → LRCLIB (time synced lyrics)**.

## Install on Arch / CachyOS (recommended)

```sh
cd lollypop-lyrics
makepkg -si
```

The package adds a pacman hook. Every time `lollypop` is installed or upgraded,
the changes are re-applied automatically.

If this machine already has the files copied in by hand, reinstall Lollypop once
so the tool starts from pristine files and keeps proper backups:

```sh
sudo pacman -S lollypop        # the hook re-applies right after
```

Remove: `sudo pacman -R lollypop-lyrics` (this reverts Lollypop to stock).

## Install on other distributions

```sh
sudo ./install.sh              # installs to /usr/local and applies
sudo ./install.sh --remove     # reverts and uninstalls
```

On Debian/Ubuntu an apt hook re-applies the changes after package updates.
Elsewhere, run `sudo lollypop-lyrics-apply` again after a Lollypop update.

## The apply tool

```sh
lollypop-lyrics-apply --status     # years / lyrics / lookup / openwith: applied | applicable | partial | conflict
sudo lollypop-lyrics-apply         # apply (safe to repeat)
sudo lollypop-lyrics-apply --revert
```

- Small edits to upstream files (`define.py`, `dialog_settings.py`, `application.py`,
  `view_decades_box.py`, `widgets_albums_decade.py`, `menu_objects.py`,
  `menu_artist.py`, `menu_actions.py`) are applied as **patches**
  with exact context, so upstream changes elsewhere in those files are kept.
- `database_lyrics.py`, `helper_lyrics.py`, `view_lyrics.py`,
  `fullscreen_lyrics.py`, `helper_ask.py` and `menu_lookup.py` are copied whole.
- Each group (years, lyrics, lookup, openwith) is all-or-nothing. If a future Lollypop changes the
  patched lines, that group is skipped with a warning and Lollypop keeps working
  unmodified for that part; the pacman transaction is never failed.
- The originals are backed up in `/var/lib/lollypop-lyrics/backup` before
  changes; `--revert` uses them.
- `lyrics.db` is never touched by install/revert.

## Updating this package after changing the code

The source of truth is a patched copy of Lollypop's Python files:

```sh
cp /path/to/lollypop/{database_lyrics,helper_lyrics,view_lyrics,fullscreen_lyrics,helper_ask,menu_lookup}.py files/
# bump pkgver in PKGBUILD, then
makepkg -si
```

If `define.py`, `dialog_settings.py`, `application.py`, the menu files or the Years files change, regenerate the
patches against stock Lollypop files with `diff -u --label a/<f> --label b/<f>`.

## License

GPL-3.0-or-later, like Lollypop itself. Based on
[Lollypop](https://gitlab.gnome.org/World/lollypop) by Cedric Bellegarde.
