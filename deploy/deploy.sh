#!/usr/bin/env bash
# Publish uptimer to the CloudPanel host. Safe to re-run: first run creates the site, cert and service.
set -euo pipefail
cd "$(dirname "$0")/.."
HOST=cloudpanel DOMAIN=uptime.cheridesigns.co.za SITEUSER=cheridesigns-uptime PORT=8750
HOME_DIR=/home/$SITEUSER

if ! ssh $HOST "id $SITEUSER" >/dev/null 2>&1; then
  PW=$(openssl rand -base64 24 | tr -d '/+=')
  ssh $HOST "sudo clpctl site:add:reverse-proxy --domainName=$DOMAIN --reverseProxyUrl='http://127.0.0.1:$PORT' --siteUser=$SITEUSER --siteUserPassword='$PW'"
fi

ssh $HOST "sudo install -d -o $SITEUSER -g $SITEUSER $HOME_DIR/app $HOME_DIR/data"
rsync -a --delete --rsync-path="sudo rsync" --chown=$SITEUSER:$SITEUSER --exclude data --exclude __pycache__ app/ $HOST:$HOME_DIR/app/
scp -q deploy/uptimer.service $HOST:/tmp/uptimer.service
ssh $HOST "sudo install -m 644 /tmp/uptimer.service /etc/systemd/system/uptimer.service && sudo systemctl daemon-reload && sudo systemctl enable uptimer >/dev/null 2>&1 && sudo systemctl restart uptimer"

if ! ssh $HOST "sudo openssl x509 -in /etc/nginx/ssl-certificates/$DOMAIN.crt -noout -issuer" 2>/dev/null | grep -qi "Let's Encrypt"; then
  ssh $HOST "sudo clpctl lets-encrypt:install:certificate --domainName=$DOMAIN"
fi
sleep 3
curl -fsS "https://$DOMAIN/api/config" && echo && echo "Deployed: https://$DOMAIN/"
