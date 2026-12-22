#!/bin/bash
# Install QuantConnect LEAN (open source, Apache-2.0) for Avyakta's Lab "LEAN CROSS-CHECK". One time, no admin
# password: the .NET 10 SDK goes into ~/.dotnet and LEAN into ~/lean. About 10 minutes and 2-3 GB, needs internet.
#   ~/ZillersIndia/mac/zillers.sh lean
set -euo pipefail
export DOTNET_ROOT="$HOME/.dotnet" PATH="$HOME/.dotnet:$PATH" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
LAUNCHER="$HOME/lean/Launcher/bin/Release/QuantConnect.Lean.Launcher.dll"

echo "1/3  .NET 10 SDK (into ~/.dotnet)"
if "$HOME/.dotnet/dotnet" --list-sdks 2>/dev/null | grep -q '^10\.'; then
  echo "     already installed"
else
  curl -fsSL https://dot.net/v1/dotnet-install.sh -o /tmp/avyakta-dotnet-install.sh
  bash /tmp/avyakta-dotnet-install.sh --channel 10.0 --install-dir "$HOME/.dotnet"
fi
dotnet --version >/dev/null

echo "2/3  LEAN source (into ~/lean)"
if [ -d "$HOME/lean/.git" ]; then
  echo "     already cloned"
else
  command -v git >/dev/null 2>&1 || { echo "git is missing. Run:  xcode-select --install   then run this again."; exit 1; }
  [ -e "$HOME/lean" ] && { echo "~/lean exists but is not a LEAN clone; move it away and run this again."; exit 1; }
  git clone --depth 1 https://github.com/QuantConnect/Lean.git "$HOME/lean"
fi

echo "3/3  Building LEAN (a few minutes)"
cd "$HOME/lean"
dotnet build Launcher/QuantConnect.Lean.Launcher.csproj -c Release -v quiet -nologo
if [ -f "$LAUNCHER" ]; then
  echo "LEAN is ready. On the Lab page, run a daily strategy, pick it under LEAN CROSS-CHECK and press RUN IN LEAN."
else
  echo "The build finished but $LAUNCHER is missing; send the output above."; exit 1
fi
