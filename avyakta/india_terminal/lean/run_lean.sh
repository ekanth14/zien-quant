#!/bin/bash
# Run one ZILLERS -> LEAN cross-check (inside WSL on Windows, natively on macOS/Linux).   usage: run_lean.sh <job.json> <data-folder> <results-folder>
# Needs: ~/.dotnet (SDK 10) and a LEAN build at ~/lean (see docs/ZILLERS_INDIA_LEAN.md).
set -euo pipefail
JOB="$1"; DATA="$2"; RESULTS="$3"
export DOTNET_ROOT="$HOME/.dotnet" PATH="$HOME/.dotnet:$PATH" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 LANG=C.UTF-8 LC_ALL=C.UTF-8
# Without the ICU library (minimal Ubuntu) the dotnet CLI aborts while setting up console encoding.
ldconfig -p 2>/dev/null | grep -q libicu || export DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
LEAN_BIN="$HOME/lean/Launcher/bin/Release"
SRC="$(cd "$(dirname "$0")/ZillersLean" && pwd)"
OUT="$HOME/zillers-lean"
[ -f "$LEAN_BIN/QuantConnect.Lean.Launcher.dll" ] || { echo "LEAN is not built at ~/lean" >&2; exit 3; }
# (Re)build the algorithm when its source is newer than the last build.
if [ ! -f "$OUT/ZillersLean.dll" ] || [ "$SRC/ZillersSignalAlgorithm.cs" -nt "$OUT/ZillersLean.dll" ] || [ "$SRC/ZillersLean.csproj" -nt "$OUT/ZillersLean.dll" ]; then
  rm -rf "$HOME/zillers-lean-src" && mkdir -p "$HOME/zillers-lean-src" "$OUT"
  cp "$SRC"/ZillersLean.csproj "$SRC"/ZillersSignalAlgorithm.cs "$HOME/zillers-lean-src/"
  dotnet build "$HOME/zillers-lean-src/ZillersLean.csproj" -c Release -v quiet -p:LeanBin="$LEAN_BIN" -o "$OUT" >&2
fi
mkdir -p "$RESULTS"
# macOS has no `timeout`; the Python bridge still stops a run after 15 minutes.
LIMIT=""; command -v timeout >/dev/null 2>&1 && LIMIT="timeout 600"
cd "$LEAN_BIN"
ZILLERS_LEAN_JOB="$JOB" $LIMIT dotnet QuantConnect.Lean.Launcher.dll \
  --algorithm-type-name Zillers.ZillersSignalAlgorithm --algorithm-language CSharp --algorithm-location "$OUT/ZillersLean.dll" \
  --data-folder "$DATA/" --results-destination-folder "$RESULTS" --close-automatically true > "$RESULTS/lean.log" 2>&1
grep -E "^.*STATISTICS::" "$RESULTS/lean.log" | sed 's/^.*STATISTICS:: //' || true
