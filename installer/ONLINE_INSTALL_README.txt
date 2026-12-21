eNSP Clone 1.0.0 在线安装说明
================================

一、用户只需要下载并运行一个文件
  从 GitHub Releases 官方页面下载 eNSP-Clone-Setup.exe 和校验文件 SHA256SUMS.txt。
  双击 eNSP-Clone-Setup.exe 即可，安装器会自动从同一个 Release 下载其余分卷并完成校验、
  合并、解压和安装；不需要手动下载 5 GB 分卷，也不需要手动安装 Ubuntu、WSL 或 VMware。

二、Release 附件说明
  eNSP-Clone-Setup.exe                 在线引导安装器（用户唯一必须下载的程序）
  eNSP-Clone-Payload.part001 ~ part003 Payload 分卷，每个都小于 2 GiB，由安装器自动下载
  manifest.json                        版本、分卷大小与 SHA-256、完整 Payload 哈希
  SHA256SUMS.txt                       全部 Release 附件的 SHA-256 校验值
  LICENSE / THIRD_PARTY_NOTICES.md    项目与第三方许可证声明
  THIRD_PARTY_LICENSES.zip            完整第三方许可证与 pyte 0.8.2 对应源码

  可选人工校验（PowerShell，在下载目录执行）：
    Get-FileHash .\eNSP-Clone-Setup.exe -Algorithm SHA256
    Get-Content .\SHA256SUMS.txt
  安装器内部也会强制校验每个分卷 SHA-256、合并后的 Payload 完整 SHA-256 以及内部条目哈希，
  校验失败会重新下载对应分卷，不会使用损坏文件继续安装。

三、安装前准备
  - 系统：Windows 11 x64（内部版本 22000 或更高）。
  - 磁盘：安装目录所在磁盘至少预留约 25 GB 可用空间（下载分卷与合并缓存峰值，以及安装余量）。
  - 权限：安装器会在需要启用 WSL/虚拟机平台或安装 WSL 时请求管理员权限（UAC）。
  - 虚拟化：需要 CPU 开启 Intel VT-x / AMD-V（SVM）；若在虚拟机中运行，需要宿主开启嵌套虚拟化。
  - 网络：安装阶段需要访问 GitHub Releases（HTTPS）。安装完成后实验运行不需要连接外部网络。
  - 已有 WSL 用户：安装器不会升级或关闭你已有的其他 WSL 发行版；仅修改本产品需要的 .wslconfig
    设置并在安装前自动备份。安装失败时会恢复 .wslconfig 并清理未完成的专用发行版。
  - 支持断点续传：下载中断、失败或重启后重新运行安装器，会从已完成的分卷片段继续；
    网络错误自动重试，也可手动重新运行继续。

四、安装过程
  1. 安装器先检查系统、磁盘空间，并从 GitHub Release 下载 3 个分卷（支持 Range 断点续传与重试）。
  2. 每个分卷校验 SHA-256，随后合并为 Payload 并再次校验完整 SHA-256 与内部清单。
  3. 提取 WSL MSI、内核、后端与桌面程序；如果 WSL/虚拟机平台未启用，会请求管理员权限启用，
     安装随包微软 WSL MSI 2.7.3.0，并在需要重启时提示你重启，重启后自动继续安装。
  4. 导入专用 WSL2 发行版 ensp-clone，部署后端，导入 6 个设备镜像（ensp-cloud、ensp-euleros-base、
     ensp-lite、ensp-pc-sta、ensp-pc、ensp-svrp）。
  5. 安装完成：创建桌面/开始菜单快捷方式与 Windows“已安装的应用”卸载入口。
     默认安装位置：有 D 盘且可写时为 D 盘根目录下的 ensp 文件夹；否则为 %LOCALAPPDATA%\eNSP-Clone。

五、失败处理与回滚
  - 所有安装错误都会显示错误代码、中文原因、处理建议和日志路径，不会无提示闪退；
    返回码 40、41 或其他内部子进程退出码会被统一捕获并转换为可读诊断，不会直接原样抛出。
  - 网络失败：保留已下载分卷片段，重新运行安装器即可续传；自动重试默认 5 次。
  - 哈希校验失败：删除损坏分卷并重新下载，不会拿错误数据安装。
  - 空间不足：在下载前、下载中、合并前均会检查并明确提示所需/可用空间。
  - 安装失败：清理本次新建但未完成的专用发行版、快捷方式、卸载入口与状态文件，恢复安装前的
    .wslconfig；升级失败时尝试恢复旧发行版备份。已校验的 Payload 缓存保留用于重试，安装成功后自动清理。
  - 安装日志：<安装目录>\install.log（默认在 %LOCALAPPDATA%\eNSP-Clone\install.log 或 D 盘 ensp 目录下）。

六、离线安装与高级参数
  保留本地离线安装能力：若 eNSP-Clone-Setup.exe 同目录存在 eNSP-Clone-Payload.dat，安装器会优先使用本地
  Payload（也可显式加 --offline）。
  常用参数：
    eNSP-Clone-Setup.exe --preflight          只检查环境，不改系统、不下载 Payload
    eNSP-Clone-Setup.exe --dry-run            下载/合并/校验完整 Payload 后停止，不写系统
    eNSP-Clone-Setup.exe --download-only      只下载并校验分卷、合并缓存，不安装
    eNSP-Clone-Setup.exe --download-base=URL  指定 Release 镜像根地址（仅 HTTPS；http 仅允许本机测试）
    eNSP-Clone-Setup.exe --cache-dir=DIR      指定分卷缓存目录
    eNSP-Clone-Setup.exe --retry-count=N --retry-delay-ms=M   调整下载重试次数与退避基数
    eNSP-Clone-Setup.exe --install-dir=DIR    指定安装目录
    eNSP-Clone-Setup.exe --upgrade            升级已有 ensp-clone 发行版（先备份，失败回滚）
    eNSP-Clone-Setup.exe --uninstall --yes    静默卸载（默认保留用户拓扑/抓包/设置，清理缓存）
    eNSP-Clone-Setup.exe --release-info       打印内嵌发布清单信息

七、许可证与源代码
  桌面程序“工具 → 许可证与第三方声明...”可查看/导出全部第三方许可证（含 pyte 0.8.2 对应源码）；
  也可运行 eNSP-Clone.exe --export-licenses=<目录> 无界面导出。
  项目源代码与许可证：https://github.com/CelesteCN/eNSP-Clone
  本项目为独立开源项目，与华为技术有限公司及其关联公司无关联，未获其赞助、授权或认可。
