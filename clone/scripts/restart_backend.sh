#!/bin/bash
# 启动/重启后端：stop_backend.sh 式地只杀 uvicorn 进程，避免 pkill 匹配到自身
set -u
pkill -f "[u]vicorn app.main" 2>/dev/null
sleep 2
cd /opt/ensp-clone || exit 1
export ENS_CLONE_DATA=/var/lib/ensp-clone
setsid nohup .venv/bin/python3 .venv/bin/uvicorn app.main:app \
  --host 0.0.0.0 --port 8010 > /tmp/ensp-backend.log 2>&1 < /dev/null &
for i in $(seq 1 30); do
  sleep 1
  if curl -s -m 2 -o /dev/null http://127.0.0.1:8010/api/state; then
    echo "backend up"
    exit 0
  fi
done
echo "backend FAILED"
tail -20 /tmp/ensp-backend.log
exit 1
