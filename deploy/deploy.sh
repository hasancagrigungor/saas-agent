#!/usr/bin/env bash
# Kodu produck.tr VPS'ine gönderir ve servisi yeniden başlatır.
# Kullanım: ./deploy/deploy.sh   (proje kökünden)
# Not: çalışan işler (video üretimi) yeniden başlatmada yarıda kalır; demo sırasında çalıştırmayın.
set -euo pipefail
HOST="${PRODUCK_HOST:-produck}"  # ~/.ssh/config içindeki Host takma adı ya da user@ip
KEY="${PRODUCK_KEY:-$HOME/.ssh/produck_vps}"
SSH="ssh -i $KEY -o BatchMode=yes"

rsync -az --delete -e "$SSH" \
  --exclude .venv --exclude data --exclude .git --exclude .claude --exclude tests \
  --exclude __pycache__ --exclude '*.pyc' --exclude .pytest_cache --exclude .env \
  ./ "$HOST":/opt/produck/app/

$SSH "$HOST" 'set -e
chown -R produck:produck /opt/produck/app
cd /opt/produck/app && sudo -u produck /opt/produck/venv/bin/pip install -q -r requirements.txt
systemctl restart produck
sleep 3
systemctl is-active produck
curl -s -o /dev/null -w "app: %{http_code}\n" http://127.0.0.1:8000/'
curl -s -o /dev/null -w "https://produck.tr -> %{http_code}\n" https://produck.tr/
