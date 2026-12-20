eNSP Clone 离线安装包（单一离线归档）

使用步骤：
1. 将整个压缩包解压到一个 NTFS 或 exFAT 分区上的同一目录（例如 D:\eNSP-Clone-Setup）。
2. 双击 eNSP-Clone-Setup.exe。
3. 安装程序会检查 Windows 11 x64、WSL、虚拟化、磁盘空间、设备镜像与专用发行版；
   如果缺少 WSL 或 Windows 虚拟机平台，会请求管理员权限（UAC）并自动安装/启用，
   需要重启时会提示并注册重启后自动继续。
4. 安装过程完全离线，不需要单独安装 Ubuntu、VMware、WSL 或手动复制设备镜像。
5. 安装完成后桌面会出现“eNSP 克隆”快捷方式；程序入口默认 D:\ensp\app\eNSP-Clone.exe，
   如果没有 D 盘则安装在 %LOCALAPPDATA%\eNSP-Clone\app\eNSP-Clone.exe。

许可证与第三方源码：
- 离线 ZIP 顶层附带 THIRD_PARTY_NOTICES.md 与 THIRD_PARTY_LICENSES/ 目录。
- 程序内可通过“工具 → 许可证与第三方声明...”查看第三方许可证文本与 pyte 源码，
  并用“导出全部（含 pyte 源码）...”导出到指定目录。
- pyte 使用 LGPL-3.0，其对应源码与替换构建说明见 THIRD_PARTY_LICENSES/README.md。

说明：由于 Windows 不允许运行大于 4GB 的单个 PE 可执行文件，本交付包是一个
ZIP 离线归档，内含小型安装器和同目录的 eNSP-Clone-Payload.dat 数据文件；
请务必先完整解压全部文件，不要只单独复制 Setup.exe。
