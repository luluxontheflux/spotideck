#!/usr/bin/env bash
# Installe (ou met à jour) le plugin SpotiDeck dans Decky Loader.
# Nécessite sudo (le dossier des plugins appartient à root).
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="/home/deck/homebrew/plugins/SpotiDeck"
OLD_DEST="/home/deck/homebrew/plugins/SpotifyDeck"

echo "==> Installation vers $DEST"
sudo mkdir -p "$DEST"
sudo rm -rf "$DEST/dist"
sudo cp "$SRC/plugin.json" "$DEST/plugin.json"
sudo cp "$SRC/main.py" "$DEST/main.py"
sudo cp "$SRC/spotify_backend.py" "$DEST/spotify_backend.py"
sudo cp "$SRC/spotify_overlay.py" "$DEST/spotify_overlay.py"
sudo cp "$SRC/dim_overlay.py" "$DEST/dim_overlay.py"
sudo cp "$SRC/package.json" "$DEST/package.json"
sudo mkdir -p "$DEST/dist"
sudo cp "$SRC/dist/index.js" "$DEST/dist/index.js"
# Stale bytecode from an older layout can mask/poison imports after an update.
sudo rm -rf "$DEST/__pycache__"
sudo chown -R root:root "$DEST"

# Supprime l'ancienne identité "SpotifyDeck" et récupère ses données éventuelles.
if [ -d "$OLD_DEST" ]; then
  echo "==> Suppression de l'ancien plugin $OLD_DEST"
  sudo rm -rf "$OLD_DEST"
fi
for sub in settings data logs; do
  old_dir="/home/deck/homebrew/$sub/SpotifyDeck"
  new_dir="/home/deck/homebrew/$sub/SpotiDeck"
  if [ -d "$old_dir" ]; then
    if [ ! -d "$new_dir" ]; then
      sudo mv "$old_dir" "$new_dir"
    else
      sudo rm -rf "$old_dir"
    fi
  fi
done

echo "==> Redémarrage de Decky (plugin_loader)"
sudo systemctl restart plugin_loader

echo "==> Terminé. Ouvre le menu ... (QAM) dans le mode jeu : un onglet SpotiDeck doit apparaître."
echo "    Logs: sudo journalctl -u plugin_loader -f"
