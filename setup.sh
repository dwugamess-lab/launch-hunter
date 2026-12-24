#!/usr/bin/env bash
# Launch Hunter installer (PRETEND money only). Run on a fresh Ubuntu server as root.
set -e
cd /opt/launchbot

echo "== Installing what the bot needs (takes about 1 minute) =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-requests python3-websocket git curl >/dev/null

if [ ! -f .env ]; then
  echo
  echo "== Paste your Telegram details (from your Notes) =="
  read -r -p "1) Paste your bot TOKEN, then press Enter: " TOKEN
  read -r -p "2) Paste your Id number from @userinfobot, then press Enter: " CHATID
  IP=$(curl -s -4 https://ifconfig.me || hostname -I | awk '{print $1}')
  cp .env.example .env
  sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=${TOKEN}|" .env
  sed -i "s|^TELEGRAM_CHAT_ID=.*|TELEGRAM_CHAT_ID=${CHATID}|" .env
  sed -i "s|^# PUBLIC_URL=.*|PUBLIC_URL=http://${IP}:8080|" .env
  chmod 600 .env
fi

if [ ! -f paper.db ]; then
  echo "== Bringing in today's recorded data (so D1/D2 start with history) =="
  curl -sfL -o paper.db https://raw.githubusercontent.com/dwugamess-lab/launch-hunter/data/paper.db || rm -f paper.db
fi

cp launchbot.service /etc/systemd/system/launchbot.service
systemctl daemon-reload
systemctl enable --now launchbot
sleep 5
if systemctl is-active --quiet launchbot; then
  echo
  echo "=============================================="
  echo " DONE. Launch Hunter is running 24/7."
  echo " Check Telegram: your bot should say 'started'."
  echo " Send /dashboard to your bot for the live screen link."
  echo "=============================================="
else
  echo "Something went wrong. Copy the lines below and send them to Claude:"
  journalctl -u launchbot -n 20 --no-pager
fi
