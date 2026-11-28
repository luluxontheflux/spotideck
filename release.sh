#!/usr/bin/env bash
# Build the plugin and produce a Decky-installable zip (plugin.json at zip root).
# Usage: ./release.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

NAME="spotideck"
VERSION="$(sed -nE 's/.*"version": *"([^"]+)".*/\1/p' package.json | head -1)"
[ -n "$VERSION" ] || { echo "!! version introuvable dans package.json" >&2; exit 1; }

echo "==> Build SpotiDeck v$VERSION"
bun run build

echo "==> Packaging $NAME.zip"
rm -f "$NAME.zip"
zip -q -r "$NAME.zip" \
  plugin.json \
  package.json \
  main.py \
  spotify_backend.py \
  spotify_overlay.py \
  dim_overlay.py \
  dist/index.js \
  LICENSE \
  README.md

echo "==> OK: $NAME.zip ($(du -h "$NAME.zip" | cut -f1))"
echo
echo "Prochaine étape :"
echo "  git tag v$VERSION && git push origin v$VERSION"
echo "  (le workflow GitHub Actions publie le zip automatiquement)"
