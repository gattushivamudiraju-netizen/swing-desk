#!/data/data/com.termux/files/usr/bin/bash
# Smart Money Scanner - one-time setup on an Android phone (Termux).
#   bash ~/smart-money-scanner/termux/setup.sh          full setup
#   bash ~/smart-money-scanner/termux/setup.sh token    only save a new Upstox token
# Your keys are saved only in ~/smart-money-scanner/.env on this phone.
set -u
export PIP_BREAK_SYSTEM_PACKAGES=1
APP="$HOME/smart-money-scanner"
cd "$APP" || { echo "Folder $APP not found. Unzip smart-money-phone.zip into your home folder first."; exit 1; }

save() {  # save KEY VALUE into .env without printing the value
  python - "$1" "$2" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".")
from smart_money.config import save_env_value
save_env_value(Path("."), sys.argv[1], sys.argv[2])
PY
}

ask_token() {
  echo
  echo "Upstox Analytics Token (optional - read-only, valid 1 year)."
  echo "Without it the site uses free Yahoo prices (may be delayed a few minutes). Press Enter to skip."
  echo "Get it at account.upstox.com/developer/apps -> Analytics tab -> Generate Token -> copy."
  echo "Paste it here (long-press -> Paste). Nothing shows while you paste. Then press Enter."
  read -rs TOKEN; echo
  if [ -n "$TOKEN" ]; then save UPSTOX_ACCESS_TOKEN "$TOKEN"; echo "Token saved on this phone."; else echo "No token entered - using Yahoo prices. Add Upstox later with: bash $APP/termux/setup.sh token"; fi
  unset TOKEN
}

if [ "${1:-}" = "token" ]; then
  ask_token
  exit 0
fi

echo "== 1/4 Updating Termux packages (a few minutes) =="
pkg update -y && pkg upgrade -y -o Dpkg::Options::="--force-confnew"
pkg install -y python tur-repo || pkg install -y python

echo "== 2/4 Installing Python libraries =="
TUR="https://termux-user-repository.github.io/pypi/"
if ! python -m pip install --extra-index-url "$TUR" --only-binary=numpy,pandas numpy pandas; then
  echo "Prebuilt pandas not found for this Python - trying the Termux package instead"
  pkg install -y python-numpy python-pandas || { echo; echo "Could not install pandas. Send Claude this message: 'pandas install failed on Termux' and the Python version: $(python -V)"; exit 1; }
fi
python -m pip install requests protobuf websocket-client || exit 1
python -c "import pandas, numpy, requests, google.protobuf, websocket; print('Libraries OK: pandas', pandas.__version__)" || exit 1

echo "== 3/4 Your settings (saved only on this phone) =="
touch .env; chmod 600 .env
ask_token
echo
read -rp "Your trading capital in rupees for position size (Enter = 500000): " CAP
[ -n "$CAP" ] && save CAPITAL "$CAP"
read -rp "Set up Telegram alerts now? (y/N): " TG
if [ "$TG" = "y" ] || [ "$TG" = "Y" ]; then
  echo "Paste your Telegram bot token (from @BotFather), then Enter:"; read -rs BT; echo
  read -rp "Your Telegram chat id: " CID
  [ -n "$BT" ] && save TELEGRAM_BOT_TOKEN "$BT"; [ -n "$CID" ] && save TELEGRAM_CHAT_ID "$CID"
  unset BT
fi

echo "== 4/4 Creating the 'scanner' command =="
cat > "$PREFIX/bin/scanner" <<'SH'
#!/data/data/com.termux/files/usr/bin/bash
# Starts the Smart Money Scanner website on this phone: http://127.0.0.1:7860
cd "$HOME/smart-money-scanner" || exit 1
termux-wake-lock 2>/dev/null
( sleep 4; termux-open-url "http://127.0.0.1:7860" 2>/dev/null ) &
echo "Scanner running. Open http://127.0.0.1:7860 in Chrome. Keep Termux open; stop with Ctrl+C."
HOST=127.0.0.1 PORT=7860 python -m webapp.server
termux-wake-unlock 2>/dev/null
SH
chmod +x "$PREFIX/bin/scanner"
echo
echo "Done. Start it any time by typing:  scanner"
echo "The first start downloads about a year of NSE data (roughly 150 MB, 10-20 minutes) - use Wi-Fi."
