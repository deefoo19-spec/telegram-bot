#!/bin/bash
# Run on the Oracle Ubuntu VM: bash deploy.sh   (put .env next to it first)
set -e
sudo apt-get update -qq && sudo apt-get install -y -qq python3-venv ffmpeg git
[ -d ~/telegram-bot ] || git clone https://github.com/deefoo19-spec/telegram-bot.git ~/telegram-bot
cd ~/telegram-bot && git pull -q
[ -f .env ] || cp ~/.env .env  # .env is never in git; upload it to ~ with scp
python3 -m venv venv && venv/bin/pip install -q -U -r requirements.txt
sudo tee /etc/systemd/system/telegram-bot.service >/dev/null <<EOF
[Unit]
After=network-online.target
[Service]
User=$USER
WorkingDirectory=$HOME/telegram-bot
ExecStart=$HOME/telegram-bot/venv/bin/python bot.py
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload && sudo systemctl enable --now telegram-bot
sudo systemctl restart telegram-bot
sleep 5 && systemctl is-active telegram-bot
