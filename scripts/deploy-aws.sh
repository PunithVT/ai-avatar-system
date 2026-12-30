#!/bin/bash
# ============================================================
# deploy-aws.sh — Bootstrap and deploy on an AWS GPU EC2 instance
#
# Tested on: Ubuntu 22.04 LTS (g5.xlarge / g6.xlarge)
# Recommended AMI: "Deep Learning OSS Nvidia Driver AMI GPU PyTorch 2.2 (Ubuntu 22.04)"
#   → CUDA + nvidia-docker2 are pre-installed, skipping installation steps
#
# Usage:
#   # On a fresh EC2 instance (plain Ubuntu 22.04):
#   bash scripts/deploy-aws.sh
#
#   # Update/redeploy on an already-configured instance — the same command:
#   bash /opt/ai-avatar-system/scripts/deploy-aws.sh
#
# An existing installation is always updated in place. Its .env.prod, uploads
# and model weights are never deleted. (--update is still accepted, and no
# longer changes anything.)
# ============================================================
set -e

REPO_URL="https://github.com/PunithVT/ai-avatar-system.git"
APP_DIR="/opt/ai-avatar-system"

echo "========================================"
echo " AI Avatar System — AWS GPU Deployment"
echo "========================================"

# ── 1. Install Docker if missing ─────────────────────────────────────────────
if ! command -v docker &>/dev/null; then
  echo "[1/6] Installing Docker..."
  curl -fsSL https://get.docker.com | sh
  usermod -aG docker ubuntu || true
  systemctl enable docker
  systemctl start docker
else
  echo "[1/6] Docker already installed — skipping"
fi

# ── 2. Install nvidia-docker2 if missing ─────────────────────────────────────
if ! dpkg -l | grep -q nvidia-docker2; then
  echo "[2/6] Installing nvidia-docker2..."
  distribution=$(. /etc/os-release; echo $ID$VERSION_ID)
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | \
    gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -s -L "https://nvidia.github.io/libnvidia-container/$distribution/libnvidia-container.list" | \
    sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
    tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update -qq
  apt-get install -y nvidia-docker2
  systemctl restart docker
  echo "nvidia-docker2 installed"
else
  echo "[2/6] nvidia-docker2 already installed — skipping"
fi

# Verify GPU is visible to Docker
echo "GPU check:"
docker run --rm --gpus all nvidia/cuda:11.8.0-base-ubuntu22.04 nvidia-smi --query-gpu=name,memory.total --format=csv,noheader \
  || { echo "ERROR: GPU not accessible in Docker. Check your instance type has a GPU."; exit 1; }

# ── 3. Clone or update the repo ──────────────────────────────────────────────
# $APP_DIR also holds what git does not: .env.prod, uploaded avatars and the
# model weights. So nothing in it is ever removed. Cloning used to start with
# `rm -rf`, and running this script twice without --update wiped a live server.
if [ -e "$APP_DIR/.git" ]; then
  echo "[3/6] Updating repo in $APP_DIR..."
  cd "$APP_DIR"
  git pull --ff-only origin main || {
    echo ""
    echo "ERROR: could not update $APP_DIR (see git's message above). Nothing was changed."
    echo "  See what was changed on this server with: cd $APP_DIR && git status"
    echo "  To keep those changes on top of the update, if git mentions local changes:"
    echo "    git stash && git pull --ff-only origin main && git stash pop"
    echo "  or, if they were committed and it cannot fast-forward:"
    echo "    git pull --rebase origin main"
    echo "  Then run this script again."
    exit 1
  }
elif [ -e "$APP_DIR" ] && [ -n "$(ls -A "$APP_DIR")" ]; then
  echo "ERROR: $APP_DIR exists but is not a git checkout, so it cannot be updated,"
  echo "  and it is not empty, so it will not be overwritten."
  echo "  Move it out of the way and run this script again."
  exit 1
else
  echo "[3/6] Cloning repo to $APP_DIR..."
  git clone "$REPO_URL" "$APP_DIR"
  cd "$APP_DIR"
fi

# ── 4. Set up environment file ───────────────────────────────────────────────
echo "[4/6] Environment setup..."
NEW_ENV=false
if [ ! -f "$APP_DIR/.env.prod" ]; then
  NEW_ENV=true
  cp "$APP_DIR/.env.prod.example" "$APP_DIR/.env.prod"
  chmod 600 "$APP_DIR/.env.prod"  # it is about to hold secrets
fi
# On every run, not only the first: servers set up by earlier versions may
# still sign logins with the placeholder printed in .env.prod.example, which
# the app now refuses to start with. Real keys are left alone.
bash "$APP_DIR/scripts/generate_secrets.sh" "$APP_DIR/.env.prod"
if [ "$NEW_ENV" = true ]; then
  echo ""
  echo "  !! ACTION REQUIRED: edit $APP_DIR/.env.prod and set at least"
  echo "       ANTHROPIC_API_KEY  (or OPENAI_API_KEY with LLM_PROVIDER=openai)"
  echo "       DATABASE_PASSWORD  (letters and digits; choose it before the first start)"
  echo "       BACKEND_URL, FRONTEND_URL and CORS_ORIGINS  (your https:// address)"
  echo "     The signing keys have been generated for you."
  echo "  Then run: bash $APP_DIR/scripts/deploy-aws.sh"
  echo ""
  exit 0
fi

# ── 5. Download MuseTalk models (first deploy only) ──────────────────────────
if [ ! -f "$APP_DIR/backend/models/MuseTalk/models/musetalkV15/unet.pth" ]; then
  echo "[5/6] Downloading MuseTalk models (~9 GB, takes 5-10 min)..."
  bash "$APP_DIR/scripts/setup_musetalk.sh"
else
  echo "[5/6] MuseTalk models already present — skipping"
fi

# ── 6. Build and start services ──────────────────────────────────────────────
echo "[6/6] Building and starting services..."
cd "$APP_DIR"
# --env-file .env.prod: compose substitutes ${VARS} in the compose files from
# this file. Without it compose read only `.env` (which a production host does
# not have), so every ${BACKEND_URL}/${DATABASE_PASSWORD} fell back to its
# development default: the frontend was BUILT to call http://localhost:8000 —
# the visitor's own machine — and Postgres was created with the placeholder
# password, whatever .env.prod said.
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml build --no-cache
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d
# nginx.conf is mounted into the container, so `up` sees nothing to do when it
# changes, and nginx would go on serving with the old one after an update.
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart nginx

# ── Done ─────────────────────────────────────────────────────────────────────
echo ""
echo "========================================"
echo " Deployment complete!"
echo "========================================"
PUBLIC_IP=$(curl -s http://169.254.169.254/latest/meta-data/public-ipv4 2>/dev/null || echo "unknown")
echo ""
echo "  Public IP   : $PUBLIC_IP"
echo "  Frontend    : http://$PUBLIC_IP"
echo "  API         : http://$PUBLIC_IP/api/v1"
echo "  API Docs    : http://$PUBLIC_IP/docs"
echo ""
echo "  GPU status  :"
docker exec avatar-backend nvidia-smi --query-gpu=name,memory.used,memory.total,temperature.gpu \
  --format=csv,noheader 2>/dev/null || echo "  (GPU info not yet available — backend still starting)"
echo ""
echo "  Logs        : docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f backend"
echo "========================================"
