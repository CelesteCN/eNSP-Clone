"""极简 pcap 解析：读经典 pcap，解出以太网/ARP/IPv4/ICMP/TCP/UDP 的摘要。

不依赖 scapy，用来给内置抓包查看器供数据。
"""
from __future__ import annotations

import socket
import struct
from pathlib import Path

ETH_TYPE = {0x0800: "IPv4", 0x0806: "ARP", 0x86DD: "IPv6"}
IP_PROTO = {1: "ICMP", 2: "IGMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP", 89: "OSPF"}


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _ip(b: bytes) -> str:
    return socket.inet_ntoa(b)


def parse(path) -> list:
    """返回数据包列表：[{no, ts, src, dst, proto, length, info}]。"""
    raw = Path(path).read_bytes()
    if len(raw) < 24:
        return []
    magic = raw[:4]
    if magic == b"\xd4\xc3\xb2\xa1":
        endian = "<"
    elif magic == b"\xa1\xb2\xc3\xd4":
        endian = ">"
    elif magic == b"\x4d\x3c\xb2\xa1":
        endian = "<"      # 纳秒精度
    else:
        return []          # pcapng 之类暂不支持

    out = []
    off = 24
    n = 0
    while off + 16 <= len(raw):
        ts_s, ts_us, cap_len, orig_len = struct.unpack(endian + "IIII", raw[off:off + 16])
        off += 16
        pkt = raw[off:off + cap_len]
        off += cap_len
        if len(pkt) < 14:
            continue
        n += 1
        out.append(_decode(n, ts_s, ts_us, pkt, orig_len))
    return out


def _decode(no, ts_s, ts_us, pkt, orig_len):
    dst_mac, src_mac, etype = _mac(pkt[0:6]), _mac(pkt[6:12]), struct.unpack(">H", pkt[12:14])[0]
    item = {"no": no, "ts": ts_s + ts_us / 1e6, "length": orig_len,
            "proto": ETH_TYPE.get(etype, f"0x{etype:04x}"),
            "src": src_mac, "dst": dst_mac, "info": "", "detail": ""}

    if etype == 0x0806 and len(pkt) >= 42:          # ARP
        op = struct.unpack(">H", pkt[20:22])[0]
        sender_ip, target_ip = _ip(pkt[28:32]), _ip(pkt[38:42])
        item["src"], item["dst"] = sender_ip, target_ip
        item["info"] = ("ARP 请求 " + target_ip if op == 1
                        else f"ARP 应答 {sender_ip} 是 {_mac(pkt[22:28])}")
        return item

    if etype != 0x0800 or len(pkt) < 34:            # 只细解 IPv4
        return item

    ip = pkt[14:]
    ihl = (ip[0] & 0x0F) * 4
    proto = ip[9]
    src_ip, dst_ip = _ip(ip[12:16]), _ip(ip[16:20])
    item["src"], item["dst"] = src_ip, dst_ip
    item["proto"] = IP_PROTO.get(proto, f"IP({proto})")
    payload = ip[ihl:]

    if proto == 1 and len(payload) >= 8:            # ICMP
        t = payload[0]
        name = {0: "Echo 应答", 8: "Echo 请求", 3: "不可达", 11: "超时"}.get(t, f"类型 {t}")
        item["info"] = name
    elif proto == 6 and len(payload) >= 20:         # TCP
        sport, dport = struct.unpack(">HH", payload[0:4])
        flags = payload[13]
        f = "".join(c for bit, c in ((0x02, "S"), (0x10, "A"), (0x08, "P"),
                                     (0x04, "R"), (0x01, "F")) if flags & bit)
        item["src"] = f"{src_ip}:{sport}"
        item["dst"] = f"{dst_ip}:{dport}"
        item["info"] = f"[{f or '·'}] seq={struct.unpack('>I', payload[4:8])[0]}"
    elif proto == 17 and len(payload) >= 8:         # UDP
        sport, dport = struct.unpack(">HH", payload[0:4])
        item["src"] = f"{src_ip}:{sport}"
        item["dst"] = f"{dst_ip}:{dport}"
        item["info"] = f"len={struct.unpack('>H', payload[4:6])[0]}"
    else:
        item["info"] = f"协议 {proto}"

    # 详情：各层头部 + 前 64 字节十六进制
    lines = [
        f"以太网: {src_mac} -> {dst_mac}  类型 {ETH_TYPE.get(etype, etype)}",
        f"IP: {src_ip} -> {dst_ip}  协议 {IP_PROTO.get(proto, proto)}  TTL {ip[8]}",
    ]
    item["detail"] = "\n".join(lines)
    item["hex"] = hexdump(pkt[:96])
    return item


def hexdump(data: bytes, width: int = 16) -> str:
    out = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"{i:04x}  {hexs:<{width * 3}}  {text}")
    return "\n".join(out)
