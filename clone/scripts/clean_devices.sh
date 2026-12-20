#!/bin/bash
# 清空所有 eNSP 设备容器和宿主侧残留 veth
set -u
curl -s -m 60 -X POST http://127.0.0.1:8010/api/stop-all >/dev/null 2>&1
sleep 2
for c in $(docker ps -aq --filter name=ensp_); do
  docker rm -f "$c" >/dev/null 2>&1
done
for i in $(ip -br link | awk '/^es/{print $1}' | cut -d@ -f1); do
  ip link del "$i" 2>/dev/null
done
echo "containers: $(docker ps -aq --filter name=ensp_ | wc -l)  links: $(ip -br link | grep -c '^es')"
