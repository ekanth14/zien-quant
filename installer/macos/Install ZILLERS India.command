#!/bin/bash
# ZILLERS India for macOS: one-click installer. Double-click this file in Finder.
#
# Installs to ~/ZillersIndia (re-running it upgrades the code and keeps your keys, password and data), then asks for
# your credentials in native dialogs. Paper trading only: nothing here can place a real order.
# Downloads only from official sources: python.org, ollama.com, dot.net (Microsoft) and github.com/QuantConnect.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/files"
APP="$HOME/ZillersIndia"
PYVER="3.12.10"
PYPKG="https://www.python.org/ftp/python/$PYVER/python-$PYVER-macos11.pkg"
LOG="$HOME/Library/Logs/ZillersIndia-install.log"
mkdir -p "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1

bold() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '\n\033[31mInstallation stopped: %s\033[0m\nLog: %s\n' "$*" "$LOG"; osascript -e "display alert \"ZILLERS India\" message \"Installation stopped: $*\" as critical" >/dev/null 2>&1 || true; exit 1; }
ask()  {   # ask "question" -> 0 for Yes
  [ "${ZILLERS_YES:-}" = "1" ] && return 0
  local r; r=$(osascript -e "button returned of (display dialog \"$1\" with title \"ZILLERS India installer\" buttons {\"Skip\", \"Yes\"} default button \"Yes\")" 2>/dev/null) || return 1
  [ "$r" = "Yes" ]
}
trap 'die "an unexpected error on line $LINENO"' ERR

clear || true
cat <<'BANNER'

   ZILLERS INDIA · NSE research & paper-trading terminal
   macOS installer

BANNER
echo "Installing to $APP   (log: $LOG)"

# ---------------------------------------------------------------- 1. this Mac
bold "1/8  Checking this Mac"
[ "$(uname)" = "Darwin" ] || die "this installer is for macOS"
[ -d "$SRC/india_terminal" ] || die "the 'files' folder is missing. Unzip the whole ZILLERS-India-macOS.zip and run the installer from inside it"
MACOS="$(sw_vers -productVersion)"; MAJOR="${MACOS%%.*}"
[ "$MAJOR" -ge 11 ] || die "macOS 11 (Big Sur) or newer is needed; this Mac has $MACOS"
ok "macOS $MACOS on $(uname -m)"
FREE_GB=$(df -g "$HOME" | awk 'NR==2{print $4}')
[ "${FREE_GB:-0}" -ge 3 ] || die "at least 3 GB of free disk space is needed (10 GB with the AI model)"
ok "$FREE_GB GB free"
curl -s -o /dev/null --max-time 15 https://www.nseindia.com/ || warn "can't reach nseindia.com right now; the terminal will retry"
# Files that came from a download are quarantined; clear it for our own scripts so they open without warnings.
xattr -dr com.apple.quarantine "$HERE" 2>/dev/null || true

# ---------------------------------------------------------------- 2. Python 3.12
bold "2/8  Python"
find_python() {
  # 3.12 first (what ZILLERS India is tested on). Never /usr/bin/python3: on a Mac without developer tools it only
  # pops up Apple's tools installer. ZILLERS_PYTHON picks a specific interpreter.
  for p in ${ZILLERS_PYTHON:-} python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
           /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.13 python3.11 python3.14 \
           /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if (3,11)<=sys.version_info[:2]<=(3,14) else 1)' 2>/dev/null; then
      command -v "$p"; return 0
    fi
  done
  return 1
}
PY="$(find_python || true)"
if [ -z "$PY" ]; then
  ask "ZILLERS India needs Python $PYVER (free, from python.org, about 45 MB). Install it now? macOS will ask for your Mac password." \
    || die "Python 3.11-3.14 is required"
  TMP="$(mktemp -d)"
  curl -fL --progress-bar "$PYPKG" -o "$TMP/python.pkg" || die "could not download Python from python.org"
  pkgutil --check-signature "$TMP/python.pkg" | grep -q "Python Software Foundation" || die "the Python installer's signature did not check out"
  echo "  Enter your Mac password to install Python (it is not shown as you type):"
  sudo installer -pkg "$TMP/python.pkg" -target / || die "Python did not install"
  rm -rf "$TMP"
  PY="$(find_python || true)"
  [ -n "$PY" ] || die "Python installed but could not be found; open a new Terminal window and run the installer again"
fi
ok "$("$PY" -V) at $PY"

# ---------------------------------------------------------------- 3. files
bold "3/8  Installing ZILLERS India"
mkdir -p "$APP/work/runtime" "$APP/work/logs"
for d in india_terminal native rust ocaml scripts config docs mac; do
  if [ -d "$SRC/$d" ]; then
    rsync -a --delete --exclude '__pycache__' --exclude 'build/' --exclude '_build/' --exclude 'target/' --exclude 'risk_gate/risk_gate' "$SRC/$d/" "$APP/$d/"
  fi
done
cp "$SRC/VERSION" "$APP/VERSION" 2>/dev/null || true
chmod +x "$APP/mac/"*.sh "$APP/india_terminal/lean/run_lean.sh"
[ -f "$APP/.env" ] && chmod 600 "$APP/.env"
ok "code in $APP (your .env, password and data are kept)"

# ---------------------------------------------------------------- 4. libraries
bold "4/8  Python libraries (numpy, pandas, scipy…)"
if [ -x "$APP/venv/bin/python" ] && ! "$APP/venv/bin/python" -c 'import sys' 2>/dev/null; then rm -rf "$APP/venv"; fi
[ -x "$APP/venv/bin/python" ] || "$PY" -m venv "$APP/venv" || die "could not create the Python environment"
"$APP/venv/bin/python" -m pip install --quiet --upgrade pip || warn "pip upgrade skipped"
if ! "$APP/venv/bin/python" -m pip install --quiet -r "$APP/india_terminal/requirements.txt" certifi; then
  # The exact versions tested on Windows may have no ready-made build for this Mac; take the newest compatible ones.
  warn "the pinned versions are not available for this Mac; installing the newest compatible versions"
  "$APP/venv/bin/python" -m pip install --quiet "numpy>=2.0" "pandas>=2.2" "scipy>=1.13" pandas-ta-classic certifi \
    || die "the Python libraries did not install (check the internet connection and run the installer again)"
fi
export SSL_CERT_FILE="$("$APP/venv/bin/python" -c 'import certifi; print(certifi.where())')"
(cd "$APP" && "$APP/venv/bin/python" -c "import india_terminal.__main__") || die "ZILLERS India failed to load; see the log"
ok "libraries installed"

# ---------------------------------------------------------------- 5. C++ and OCaml engines (optional)
bold "5/8  Native engines: C++ quant kernels and the OCaml risk gate (optional)"
if ! xcode-select -p >/dev/null 2>&1; then
  if ask "Build the C++ quant kernels? This needs Apple's free Command Line Tools (about 1 GB). Without them ZILLERS India uses the Python versions."; then
    xcode-select --install >/dev/null 2>&1 || true
    echo "  Finish the Apple installer window that opened; this waits up to 30 minutes…"
    for _ in $(seq 1 180); do xcode-select -p >/dev/null 2>&1 && break; sleep 10; done
  fi
fi
if xcode-select -p >/dev/null 2>&1 && (cd "$APP" && "$APP/venv/bin/python" scripts/build_native.py >/dev/null 2>&1); then
  ok "C++ quant kernels built"
else
  warn "C++ kernels not built (the Python versions are used; startup shows a warning only)"
fi
if { command -v cargo >/dev/null 2>&1 || [ -x "$HOME/.cargo/bin/cargo" ]; } && xcode-select -p >/dev/null 2>&1 \
  && (cd "$APP" && "$APP/venv/bin/python" scripts/build_rust.py >/dev/null 2>&1); then
  ok "Rust core built (faster Markets list, scan, ranking, labs and paper ledger)"
else
  warn "Rust core not built (needs Rust from rustup.rs; the Python versions are used and startup shows a warning only)"
fi
if ! command -v ocamlfind >/dev/null 2>&1 && ! command -v ocamlopt >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
  ask "Install OCaml with Homebrew to build the OCaml risk gate (a second, independent check of every paper order's risk)?" \
    && brew install ocaml >/dev/null 2>&1 || true
fi
if command -v ocamlopt >/dev/null 2>&1 && (cd "$APP/ocaml/risk_gate" && rm -f risk_gate && ocamlopt -o risk_gate risk_gate.ml >/dev/null 2>&1); then
  ok "OCaml risk gate built"
else
  warn "OCaml risk gate not built (needs OCaml from Homebrew; startup shows a warning only)"
fi

# ---------------------------------------------------------------- 6. Ollama + the AI model (needed for paper trading)
bold "6/8  Local AI (Ollama + qwen3:8b), used by the pre-trade debate and strategy discovery"
OLLAMA_UP() { curl -s --max-time 3 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; }
if ! OLLAMA_UP && [ ! -d /Applications/Ollama.app ] && [ ! -d "$HOME/Applications/Ollama.app" ]; then
  if ask "Install Ollama and the qwen3:8b model (free, about 5.5 GB)? The paper fleet's startup checks need it; research pages work without it."; then
    TMP="$(mktemp -d)"
    curl -fL --progress-bar https://ollama.com/download/Ollama-darwin.zip -o "$TMP/Ollama.zip" || die "could not download Ollama"
    ditto -x -k "$TMP/Ollama.zip" "$TMP/x"
    codesign --verify --deep "$TMP/x/Ollama.app" 2>/dev/null || die "Ollama's signature did not check out"
    DEST=/Applications; [ -w "$DEST" ] || DEST="$HOME/Applications"; mkdir -p "$DEST"
    rm -rf "$DEST/Ollama.app"; mv "$TMP/x/Ollama.app" "$DEST/"; rm -rf "$TMP"
    ok "Ollama installed in $DEST"
  fi
fi
if ! OLLAMA_UP; then
  for d in /Applications "$HOME/Applications"; do [ -d "$d/Ollama.app" ] && open -g "$d/Ollama.app" && break; done
  for _ in $(seq 1 60); do OLLAMA_UP && break; sleep 2; done
fi
if OLLAMA_UP; then
  if curl -s http://127.0.0.1:11434/api/tags | grep -q '"qwen3:8b"'; then
    ok "qwen3:8b ready"
  else
    echo "  Downloading qwen3:8b (about 5 GB; this takes a while)…"
    if curl -sN http://127.0.0.1:11434/api/pull -d '{"model":"qwen3:8b"}' | "$APP/venv/bin/python" "$APP/mac/pull_progress.py"; then
      ok "qwen3:8b ready"
    else
      warn "the model download did not finish; run the installer again later"
    fi
  fi
else
  warn "Ollama is not running: research works, but RUN CHECKS will not pass until it is installed"
fi

# ---------------------------------------------------------------- 7. QuantConnect LEAN (optional)
bold "7/8  QuantConnect LEAN cross-check (optional)"
if [ -f "$HOME/lean/Launcher/bin/Release/QuantConnect.Lean.Launcher.dll" ]; then
  ok "LEAN already built in ~/lean"
elif ask "Install QuantConnect LEAN for the Lab's independent cross-check (.NET 10 SDK + LEAN, about 2 GB, 10-15 minutes)?"; then
  if [ ! -x "$HOME/.dotnet/dotnet" ]; then
    curl -fsSL https://dot.net/v1/dotnet-install.sh -o /tmp/dotnet-install.sh \
      && bash /tmp/dotnet-install.sh --channel 10.0 --install-dir "$HOME/.dotnet" >/dev/null || warn ".NET did not install"
  fi
  if [ -x "$HOME/.dotnet/dotnet" ]; then
    if [ ! -d "$HOME/lean/Launcher" ]; then
      TMP="$(mktemp -d)"
      echo "  Downloading LEAN from github.com/QuantConnect/Lean…"
      curl -fL --progress-bar https://codeload.github.com/QuantConnect/Lean/zip/refs/heads/master -o "$TMP/lean.zip" \
        && ditto -x -k "$TMP/lean.zip" "$TMP" && mv "$TMP/Lean-master" "$HOME/lean" || warn "LEAN download failed"
      rm -rf "$TMP"
    fi
    echo "  Building LEAN…"
    (cd "$HOME/lean" && DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 "$HOME/.dotnet/dotnet" build Launcher/QuantConnect.Lean.Launcher.csproj -c Release -v quiet >/dev/null 2>&1) \
      && ok "LEAN built in ~/lean" || warn "LEAN did not build (the rest of ZILLERS India works without it)"
  fi
else
  warn "LEAN skipped (the Lab's own engine works; only the cross-check panel is unavailable)"
fi

# ---------------------------------------------------------------- 8. credentials, shortcuts, start
bold "8/8  Your credentials"
echo "  Answer the questions in the dialog windows."
set +e
"$APP/venv/bin/python" "$APP/mac/setup_wizard.py"; WIZ=$?
set -e
SHORT="$HOME/Desktop/ZILLERS India"
mkdir -p "$SHORT" 2>/dev/null || SHORT="$APP/Shortcuts"; mkdir -p "$SHORT"
shortcut() { printf '#!/bin/bash\n%s\n' "$2" >"$SHORT/$1.command"; chmod +x "$SHORT/$1.command"; }
shortcut "ZILLERS India"           "\"$APP/mac/zillers.sh\" open"
shortcut "FYERS Daily Login"       "\"$APP/mac/zillers.sh\" login; read -n1 -p 'Press any key to close'"
shortcut "ZILLERS India Settings"  "\"$APP/venv/bin/python\" \"$APP/mac/setup_wizard.py\" && \"$APP/mac/zillers.sh\" restart"
shortcut "Stop ZILLERS India"      "\"$APP/mac/zillers.sh\" stop"
shortcut "Uninstall ZILLERS India" "bash \"$APP/mac/uninstall.sh\""
ok "shortcuts in $SHORT"
"$APP/mac/zillers.sh" restart || die "ZILLERS India did not start; see $APP/work/logs/server.log"
open "http://127.0.0.1:${ZILLERS_PORT:-8900}/system"
bold "Done. ZILLERS India is running at http://127.0.0.1:${ZILLERS_PORT:-8900}"
[ "$WIZ" -eq 0 ] || warn "setup was not finished: open 'ZILLERS India Settings' in $SHORT"
echo "  It fills its market data in the background the first time (about 30-60 minutes for 2,000 NSE stocks)."
echo "  Paper trading only. You can close this window."
