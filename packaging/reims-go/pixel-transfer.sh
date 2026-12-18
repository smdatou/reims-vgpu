#!/bin/sh
# macOS only. Never claim an existing preference as ours.
set -eu
[ "$(uname -s)" = Darwin ] && [ "$(id -u)" != 0 ] || {
    echo "Use the logged-in macOS account." >&2
    exit 2
}
domain=com.apple.coremedia
key=allowHardwareTransferSession
state_dir="$HOME/Library/Application Support/ReimsGoSkydive"
marker="$state_dir/previously-unset"
current() { /usr/bin/defaults read "$domain" "$key" 2>/dev/null || echo absent; }
state=$(current)
case "${1:-status}" in
  status) ;;
  apply)
    case "$state" in
      absent)
        umask 077
        mkdir -p "$state_dir"
        mkdir "$marker"
        if ! /usr/bin/defaults write "$domain" "$key" -bool false; then
            rmdir "$marker"
            exit 1
        fi
        ;;
      0) echo 'Already disabled. Retaining the current preference.' ;;
      *) echo 'Existing preference left unchanged.' >&2; exit 3 ;;
    esac
    test "$(current)" = 0 ;;
  restore)
    if [ ! -d "$marker" ]; then
        echo 'No change recorded by this script. Keeping the current preference.'
    else
        case "$state" in
          0) /usr/bin/defaults delete "$domain" "$key" ;;
          absent) ;;
          *) echo 'Preference changed since apply. Leaving it untouched.' >&2; exit 3 ;;
        esac
        test "$(current)" = absent
        rmdir "$marker"
    fi ;;
  *) echo 'Use status, apply, or restore.' >&2; exit 2 ;;
esac
printf '%s %s = %s\n' "$domain" "$key" "$(current)"
