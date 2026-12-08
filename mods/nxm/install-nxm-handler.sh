#!/usr/bin/env bash
# Run by the operator (outside the sandbox). Registers pi-mods-nxm as the nxm:// handler.
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
handler="$here/pi-mods-nxm"
apps="$HOME/.local/share/applications"

chmod +x "$handler"
mkdir -p "$apps"
sed "s|^Exec=.*|Exec=$handler %u|" "$here/pi-mods-nxm.desktop" > "$apps/pi-mods-nxm.desktop"

xdg-mime default pi-mods-nxm.desktop x-scheme-handler/nxm
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$apps"
fi
echo "x-scheme-handler/nxm -> $(xdg-mime query default x-scheme-handler/nxm)"
