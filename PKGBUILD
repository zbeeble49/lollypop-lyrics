# Local package: re-applies the lyrics / years changes to Arch's lollypop.
# Build & install:  makepkg -si
pkgname=lollypop-lyrics
pkgver=1.0.14
pkgrel=1
pkgdesc="Synced Apple Music style lyrics (SQLite lyrics.db, LRCLIB) and per-year Years view for Lollypop"
arch=('any')
license=('GPL-3.0-or-later')
depends=('lollypop' 'patch' 'python')
optdepends=('python-beautifulsoup4: plain lyrics from Bing/Genius')
install=lollypop-lyrics.install
# Local package: files are taken from this directory (see package())
source=()

package() {
    cd "$startdir"
    install -Dm755 lollypop-lyrics-apply "$pkgdir/usr/bin/lollypop-lyrics-apply"
    install -Dm644 pacman/lollypop-lyrics.hook \
        "$pkgdir/usr/share/libalpm/hooks/lollypop-lyrics.hook"
    install -Dm644 -t "$pkgdir/usr/share/lollypop-lyrics/patches" \
        patches/years.patch patches/lyrics-settings.patch \
        patches/lyrics-fullscreen.patch patches/lookup-menu.patch patches/open-with.patch
    install -Dm644 -t "$pkgdir/usr/share/lollypop-lyrics/files" \
        files/database_lyrics.py files/helper_lyrics.py files/view_lyrics.py \
        files/fullscreen_lyrics.py files/menu_lookup.py files/helper_ask.py
}
