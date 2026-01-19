#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/api"

echo "Deploying API in $APP_DIR"
cd "$APP_DIR"
git pull --rebase
sudo systemctl restart api.service
systemctl is-active api.service