#!/bin/bash
# 冷启动：必要时拉起 dockerd 和后端，幂等，可反复执行。
# 桌面端 .exe 通过 `wsl -u root -e bash -lc "bash /opt/ensp-clone/scripts/start_all.sh"` 调用。
set -u
LOG=/var/log/ensp-clone.log
PORT=8010

mkdir -p /var/lib/ensp-clone

# 1) dockerd：必须用 setsid 脱离当前 shell，否则 bash -c 退出时会被带走
if ! pgrep -x dockerd >/dev/null; then
  setsid nohup dockerd --bridge=none --iptables=false --ip6tables=false \
    > /var/log/dockerd.log 2>&1 < /dev/null &
fi
for _ in $(seq 1 60); do
  [ -S /var/run/docker.sock ] && docker ps >/dev/null 2>&1 && break
  sleep 1
done

# 2) 后端
if ! curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/state"; then
  cd /opt/ensp-clone || exit 1
  ENS_CLONE_DATA=/var/lib/ensp-clone setsid nohup .venv/bin/python3 .venv/bin/uvicorn \
    app.main:app --host 0.0.0.0 --port "$PORT" > "$LOG" 2>&1 < /dev/null &
  for _ in $(seq 1 90); do
    curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/state" && break
    sleep 1
  done
fi

if curl -s -m 3 -o /dev/null "http://127.0.0.1:$PORT/api/state"; then
  echo "backend: up"
  exit 0
fi
echo "backend: down"
tail -5 "$LOG" 2>/dev/null
exit 1
