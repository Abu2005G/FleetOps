#!/usr/bin/env bash
# GCE VM startup script: installs Docker, clones FleetOps, builds and runs it.
# Runs as root on every boot; idempotent (git pull + up -d --build is safe to repeat).
set -euxo pipefail

REPO_URL="https://github.com/Abu2005G/FleetOps.git"
APP_DIR="/opt/fleetops"

if ! command -v docker >/dev/null 2>&1; then
  apt-get update -y
  apt-get install -y ca-certificates curl gnupg git
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | tee /etc/apt/sources.list.d/docker.list > /dev/null
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

if [ -d "$APP_DIR/.git" ]; then
  cd "$APP_DIR"
  git fetch --depth=1 origin main
  git reset --hard origin/main
else
  rm -rf "$APP_DIR"
  git clone --depth=1 "$REPO_URL" "$APP_DIR"
  cd "$APP_DIR"
fi

docker compose up -d --build
