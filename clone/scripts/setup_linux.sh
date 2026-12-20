#!/usr/bin/env bash
# 在 WSL2 的 Ubuntu（或普通 Ubuntu）里一次性装好运行环境。
# 前置：Windows 已启用 WSL2 并重启；本脚本在 Ubuntu 终端里执行。
#   bash clone/scripts/setup_linux.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
SRC="${SRC:-$SCRIPT_DIR/..}"
EXPORT="${EXPORT:-$ROOT_DIR/export}"
DST="${DST:-$HOME/ensp-clone}"
DATA="${ENS_CLONE_DATA:-/var/lib/ensp-clone}"

echo "[1/5] 安装 Docker、Python、iproute2"
sudo apt-get update
sudo apt-get install -y docker.io python3-venv python3-pip iproute2 util-linux rsync tcpdump

echo "[2/5] 启动 Docker"
if ! sudo docker info >/dev/null 2>&1; then
  if [ -d /run/systemd/system ]; then
    sudo systemctl enable --now docker
  else
    # WSL2 默认没有 systemd，systemctl/service 都起不了 docker，直接后台跑 dockerd
    sudo nohup dockerd --bridge=none --iptables=false --ip6tables=false >/var/log/dockerd.log 2>&1 &
  fi
fi
for i in $(seq 1 30); do
  sudo docker info >/dev/null 2>&1 && break
  sleep 1
done
sudo docker info >/dev/null

echo "[3/5] 导入设备镜像（已存在会很快）"
shopt -s nullglob
for f in "$EXPORT"/*.tar; do
  echo "  load $(basename "$f")"
  sudo docker load -i "$f"
done

echo "[4/5] 复制项目到 Linux 文件系统 $DST"
mkdir -p "$DST"
rsync -a --delete \
  --exclude data --exclude .venv --exclude __pycache__ \
  "$SRC"/ "$DST"/

echo "[5/5] 建虚拟环境"
cd "$DST"
python3 -m venv .venv
PIP_INDEX="${PIP_INDEX:-https://mirrors.aliyun.com/pypi/simple/}"
.venv/bin/pip install -q -i "$PIP_INDEX" -U pip
.venv/bin/pip install -q -i "$PIP_INDEX" -r requirements.txt

sudo mkdir -p "$DATA"
sudo chown -R "$USER":"$USER" "$DATA"

cat <<EOF

装好了。启动：

  cd $DST
  sudo ENS_CLONE_DATA=$DATA .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8010

然后 Windows 浏览器打开 http://localhost:8010

先单独验证 VRP 控制台（可选）：

  sudo bash $DST/scripts/smoke_vrp.sh

注意：起路由器要在容器 netns 里建 eth0，连线要用宿主机的 ip/nsenter，
所以后端必须以 root 跑在 Docker 守护进程同一个 Linux 内核里
（WSL2 里装 Docker Engine，或原生 Linux）。
只开 Docker Desktop、后端跑在 Windows 上是不行的，路由器起不来。
EOF
