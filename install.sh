#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${INSTALL_DIR:-$HOME/.local/bin}"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_NAME="com.local.agyp-keepalive.plist"

mkdir -p "$INSTALL_DIR"
install -m 755 "$SCRIPT_DIR/bin/agyp" "$INSTALL_DIR/agyp"
echo "[+] Installed agyp -> $INSTALL_DIR/agyp"

if [[ "${1:-}" == "--with-keepalive" ]]; then
  if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "[!] LaunchAgent is only supported on macOS."
    exit 1
  fi
  mkdir -p "$LAUNCH_AGENTS_DIR"
  sed -e "s|__AGYP_BIN__|$INSTALL_DIR/agyp|g" \
      -e "s|__USER_HOME__|$HOME|g" \
      "$SCRIPT_DIR/launchd/${PLIST_NAME}.example" > "$LAUNCH_AGENTS_DIR/$PLIST_NAME"
  launchctl unload "$LAUNCH_AGENTS_DIR/$PLIST_NAME" 2>/dev/null || true
  launchctl load "$LAUNCH_AGENTS_DIR/$PLIST_NAME"
  echo "[+] Installed & loaded LaunchAgent -> $LAUNCH_AGENTS_DIR/$PLIST_NAME"
fi

cat <<EOF

下一步：
1. 确保 $INSTALL_DIR 在你的 PATH 中：
   export PATH="\$HOME/.local/bin:\$PATH"
2. 登录 agy 后保存账号快照：
   agyp save planner
   agyp save exec1
   agyp status
EOF
