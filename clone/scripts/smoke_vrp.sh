#!/usr/bin/env bash
# 在 Linux + Docker 上单独验证 svrp 镜像的 VRP 控制台，不依赖 Web 后端。
# 用法：sudo bash scripts/smoke_vrp.sh [镜像名]
#
# 和 app/driver.py 走同一条启动链：
#   1. 容器先用 hold entrypoint 挂住；
#   2. 宿主机建 eth0（172.17.0.10）并放进容器 netns；
#   3. 写 /home/.ensp_ready 放行 /init.sh；
#   4. 等 20000 / 20200，再进 VRP CLI。
set -euo pipefail

IMAGE="${1:-localhost/ensp-svrp:1.0.0}"
NAME="ensp_smoke_$$"
VOL="$(mktemp -d /tmp/ensp-smoke.XXXXXX)"
MGMT="esm$(printf '%05d' $$)"

cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  ip link del "$MGMT" >/dev/null 2>&1 || true
  rm -rf "$VOL"
}
trap cleanup EXIT

mkdir -p "$VOL/home" "$VOL/data"
cat > "$VOL/home/vrpfile.ini" <<'EOF'
[startup config information]
startup file = "1.cfg"
next startup file = "1.cfg"

[startup paf information]
startup paf file = ""
next startup paf file = ""

[startup license information]
startup license file = ""
next startup license file = ""

[startup mode information]
startup mode = "data"
next startup mode = "data"
EOF
printf '#\n' > "$VOL/home/1.cfg"
chmod -R 777 "$VOL"

echo "[1/4] 启动容器 $NAME（先挂住，等 eth0）"
docker run -dit \
  --name "$NAME" \
  --hostname "$NAME" \
  --privileged \
  --network none \
  --shm-size 1g \
  --memory 8g \
  --entrypoint /bin/bash \
  -e DOCKER0_IP=N/A \
  -e REBOOT_ON_EXCEPTION=0 \
  -e SLOT_ID=1 \
  -e SVRP_OUTER_PUBLISH=1 \
  -e ENSP_HOST_IP_ADDRESS=1.1.1.1 \
  -e SHARED_HOME_PATH=/home/ \
  -e SAVECFG_PATH=/opt/svrp/router1/1-17/vrpv8/home/ \
  -e SAVELOG_PATH=/opt/svrp/router1/1-17/vrpv8/logfile/ \
  -e HOT_STATS_HOME_PATH=/opt/vrpv8/data/ \
  -e HOT_STATS_CFG_PATH=/opt/vrpv8/conf/ \
  -e HOT_STATS_LOG_PATH=/opt/svrp/router1/1-17/vrpv8/logfile/ \
  -v "$VOL/home:/home" \
  -v "$VOL/data:/opt/vrpv8/data" \
  "$IMAGE" -c 'while [ ! -e /home/.ensp_ready ]; do sleep 0.1; done; rm -f /home/.ensp_ready; exec /init.sh' \
  >/dev/null

PID=0
for _ in $(seq 1 50); do
  PID="$(docker inspect -f '{{.State.Pid}}' "$NAME" 2>/dev/null || echo 0)"
  [ "$PID" != "0" ] && break
  sleep 0.1
done
if [ "$PID" = "0" ]; then
  echo "容器没起来"
  docker logs --tail 40 "$NAME" || true
  exit 1
fi

echo "[2/4] 建 eth0 并放行 /init.sh"
ip link add "$MGMT" type veth peer name "${MGMT}p"
ip link set "${MGMT}p" netns "$PID"
nsenter -t "$PID" -n ip link set "${MGMT}p" name eth0
nsenter -t "$PID" -n ip addr add 172.17.0.10/24 dev eth0
nsenter -t "$PID" -n ip link set eth0 up
ip link set "$MGMT" up
: > "$VOL/home/.ensp_ready"

echo "[3/4] 等待 VRP 控制台网关 20200（最多 5 分钟）"
ok=0
for _ in $(seq 1 150); do
  if docker exec "$NAME" sh -c "awk '\$2 ~ /:4EE8$/ {f=1} END {exit !f}' /proc/net/tcp /proc/net/tcp6" >/dev/null 2>&1; then
    ok=1
    break
  fi
  if [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" != "true" ]; then
    break
  fi
  sleep 2
done

if [ "$ok" != "1" ]; then
  echo "控制台网关没起来，容器日志："
  docker logs --tail 60 "$NAME" || true
  echo "启动脚本日志："
  docker exec "$NAME" sh -c 'cat /home/startup.log 2>/dev/null | tail -60' || true
  exit 1
fi

echo "[4/4] 进入 VRP CLI（Ctrl+] 退出，退出后自动清理容器）"
docker exec -it -u ftpvrpv8 "$NAME" /opt/svrp/bin/time_client_tcp 1
