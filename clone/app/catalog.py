"""设备型号表。

AP 覆盖半径只在这里定义：桌面端从 /api/state 的 cover_radius 读，
后端三处关联判定也用它。以前这个数散在 4 处，改漏过两次。

router 用 eNSP Pro 的 svrp 镜像（NE40E）。镜像里有两块板：
  - 1-17 主控板（mmb），自带 1 个管理口 GE0/0/0 → 容器 eth0
  - 1-3  接口板（lc），自带 10 个口 GE3/0/0..9 → 容器 eth1..eth10
所以拓扑端口从 0 开始编号，对应容器 eth1..eth10。
"""

from .profiles import interface_name, profile_for_device_type

try:
    from . import qemu_runtime as _qemu_runtime
    _QEMU_CATALOG = _qemu_runtime.catalog_entries()
except Exception as _e:  # 清单损坏时不影响已有 Docker/host-only 设备
    _QEMU_CATALOG = {}
    print(f"[catalog] 加载 QEMU 镜像清单失败: {_e}")

AP_COVER_RADIUS = 380         # AP 光圈半径（px），同时也是 STA 关联判定距离

CATALOG = {
    "router": {
        "label": "NE40E 路由器",
        "image": "localhost/ensp-svrp:1.0.0",
        "ports": 10,
        "port_base": 1,
        "if_prefix": "GE3/0/",
        "color": "#4f8cff",
        "ram": "约 1.4G",
        "mem_limit": "2g",
        "mem_budget_mb": 2048,
    },
    "switch": {
        "label": "ENSP-LSW 交换机",
        "image": None,
        "ports": 10,
        "port_base": 0,
        "if_prefix": "GE1/0/",
        "first_index": 1,
        "color": "#6aa84f",
        "ram": "不占内存（宿主机软件转发）",
        "mem_limit": None,
        "mem_budget_mb": 0,
        # 交换机没有容器：端口就是宿主机上的 veth，二层转发在驱动里做
        "host_only": True,
    },
    "cloud": {
        "label": "云（虚拟桥接）",
        "image": None,
        "ports": 24,
        "port_base": 0,
        "if_prefix": "Ethernet0/0/",
        "color": "#8ea9c1",
        "ram": "不占内存（宿主机软件转发）",
        "mem_limit": None,
        "mem_budget_mb": 0,
        # 和交换机一样没有容器：只做端口之间的二层连通
        "host_only": True,
    },
    "sta": {
        "label": "STA 无线终端",
        "image": "localhost/ensp-pc-sta:fixed",
        "ports": 1,
        "port_base": 0,
        "if_prefix": "Wlan0/0/",
        "color": "#d29922",
        "ram": "约 100M",
        "mem_limit": "512m",
        "mem_budget_mb": 512,
    },
    "ap": {
        "label": "AP 无线接入点",
        "image": None,
        "ports": 1,
        "port_base": 0,
        "if_prefix": "MultiGE0/0/",
        "first_index": 0,
        "color": "#8ea9c1",
        "ram": "不占内存（占位设备，暂无无线）",
        "mem_limit": None,
        "mem_budget_mb": 0,
        "host_only": True,
    },
    "ac": {
        "label": "AC 无线控制器",
        "image": None,
        "ports": 10,
        "port_base": 0,
        "if_prefix": "GE0/0/",
        "first_index": 1,
        "color": "#8ea9c1",
        "ram": "不占内存（宿主机二层转发）",
        "mem_limit": None,
        "mem_budget_mb": 0,
        "host_only": True,
    },
    "usg": {
        "label": "USG 防火墙",
        "image": None,
        "ports": 10,
        "port_base": 0,
        "if_prefix": "GE0/0/",
        "color": "#8ea9c1",
        "ram": "不占内存（宿主机二层转发，无安全策略）",
        "mem_limit": None,
        "mem_budget_mb": 0,
        "host_only": True,
    },
    "pc": {
        "label": "PC 终端",
        "image": "localhost/ensp-pc:1.0.0",
        "ports": 1,
        "port_base": 0,
        "if_prefix": "GE1/0/",
        "color": "#d29922",
        "ram": "约 100M",
        "mem_limit": "512m",
        "mem_budget_mb": 512,
    },
}

# QEMU/KVM 真实镜像设备（清单由 clone/app/qemu_images.json 声明）
CATALOG.update(_QEMU_CATALOG)


def _sync_from_profiles():
    """接口命名/端口数/起始序号的唯一来源是 Profile（M6 §5.2）。"""
    for dtype, cfg in CATALOG.items():
        prof = profile_for_device_type(dtype)
        if prof is None or not prof.interface_naming:
            continue
        naming = prof.interface_naming
        cfg["ports"] = int(naming["count"])
        cfg["if_prefix"] = naming["prefix"]
        cfg["first_index"] = int(naming["first_index"])


_sync_from_profiles()


def if_name(dtype, port):
    """端口号 → 接口名（由 Profile.interface_naming 生成，和桌面端 IFACE_SPEC 一致）。"""
    prof = profile_for_device_type(dtype)
    if prof is not None and prof.interface_naming:
        return interface_name(prof, port)
    cfg = CATALOG[dtype]
    return f"{cfg['if_prefix']}{cfg.get('first_index', 0) + port}"


def pcish(dtype):
    """PC 类设备（终端 / 无线 STA）共用 ensp-pc 镜像和 IP 配置流程。"""
    return dtype in ("pc", "sta")
