#!/bin/bash
set -e
UNIX_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(dirname "$UNIX_DIR")"
BIN_DIR="$HOME/.local/bin"

chmod +x "$UNIX_DIR/agyud" "$UNIX_DIR/agyp" "$REPO_ROOT/core/patch_agy.py" 2>/dev/null || true
mkdir -p "$BIN_DIR"
ln -sf "$UNIX_DIR/agyud" "$BIN_DIR/agyud"
[ -f "$UNIX_DIR/agyp" ] && ln -sf "$UNIX_DIR/agyp" "$BIN_DIR/agyp"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
    grep -q 'export PATH="$HOME/.local/bin:$PATH"' "$HOME/.zshrc" 2>/dev/null || \
        echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.zshrc"
fi
echo "[DONE] macOS agy-extension installed!"
