#!/bin/bash
# Remove ZILLERS India from this Mac. Moves ~/ZillersIndia to the Trash (so it can still be recovered from there).
# Python, Ollama and its model, .NET and ~/lean are left installed: remove those yourself if nothing else uses them.
set -u
APP="$HOME/ZillersIndia"
AGENT="$HOME/Library/LaunchAgents/online.zienorganisation.zillersindia.plist"
r=$(osascript -e 'button returned of (display dialog "Remove ZILLERS India from this Mac?\n\n~/ZillersIndia moves to the Trash, including your keys (.env), the paper ledger and the downloaded market data. Empty the Trash to delete them for good." with title "Uninstall ZILLERS India" buttons {"Cancel", "Move to Trash"} default button "Cancel" with icon caution)' 2>/dev/null) || exit 0
[ "$r" = "Move to Trash" ] || exit 0
[ -x "$APP/mac/zillers.sh" ] && "$APP/mac/zillers.sh" stop
rm -f "$AGENT"
osascript -e "tell application \"Finder\" to delete POSIX file \"$APP\"" >/dev/null && echo "ZILLERS India moved to the Trash."
osascript -e "tell application \"Finder\" to delete POSIX file \"$HOME/Desktop/ZILLERS India\"" >/dev/null 2>&1 || true
echo "Done. Python, Ollama, .NET and ~/lean were left installed."
