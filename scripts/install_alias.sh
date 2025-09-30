#!/usr/bin/env bash
set -euo pipefail

ALIAS_LINE="alias gtodo='uv run gtodo'"

detect_shell_rc() {
  case "${SHELL##*/}" in
    bash)
      # Prefer ~/.bashrc; macOS login shells may use ~/.bash_profile
      [ -f "$HOME/.bashrc" ] && { echo "$HOME/.bashrc"; return; }
      echo "$HOME/.bash_profile"
      ;;
    zsh)  echo "$HOME/.zshrc" ;;
    fish) echo "$HOME/.config/fish/config.fish" ;;
    *)    echo "$HOME/.profile" ;;
  esac
}

RC_FILE="$(detect_shell_rc)"
mkdir -p "$(dirname "$RC_FILE")"
touch "$RC_FILE"

if grep -Fxq "$ALIAS_LINE" "$RC_FILE"; then
  echo "Alias already present in $RC_FILE"
else
  echo "$ALIAS_LINE" >> "$RC_FILE"
  echo "Added alias to $RC_FILE"
fi

case "${SHELL##*/}" in
  bash|zsh) . "$RC_FILE" ;;
  fish)     fish -c "source $RC_FILE" ;;
  *)        echo "Restart your shell or run: . \"$RC_FILE\"" ;;
esac

echo 'Try: gtodo "Test task due:tomorrow"'

