#!/usr/bin/env bash
# Generic installer (non-Arch, or Arch without building the package).
#   sudo ./install.sh            install + apply
#   sudo ./install.sh --remove   revert + uninstall
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
SHARE=/usr/local/share/lollypop-lyrics
BIN=/usr/local/bin/lollypop-lyrics-apply
APT_HOOK=/etc/apt/apt.conf.d/99lollypop-lyrics

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo" >&2; exit 1
fi
if command -v pacman >/dev/null; then
    echo "Arch detected: 'makepkg -si' gives you automatic re-apply on updates."
fi

if [[ "${1:-}" == "--remove" ]]; then
    [[ -x $BIN ]] && "$BIN" --revert
    rm -rf "$SHARE" "$BIN" "$APT_HOOK"
    echo "Removed."
    exit 0
fi

install -Dm755 lollypop-lyrics-apply "$BIN"
install -Dm644 -t "$SHARE/patches" patches/*.patch
install -Dm644 -t "$SHARE/files" files/*.py
if [[ -d /etc/apt/apt.conf.d ]]; then
    # Re-apply after apt/dpkg runs (e.g. lollypop updates)
    echo 'DPkg::Post-Invoke {"if [ -x /usr/local/bin/lollypop-lyrics-apply ]; then /usr/local/bin/lollypop-lyrics-apply --quiet || true; fi";};' > "$APT_HOOK"
    echo "Installed apt hook: changes are re-applied after package updates."
else
    echo "Note: re-run 'sudo lollypop-lyrics-apply' after Lollypop updates."
fi
"$BIN"
echo "Enable synced lyrics: Lollypop Settings > Network > Lyrics > LRCLIB"
