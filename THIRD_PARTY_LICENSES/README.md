# 第三方许可证文本 / Third-Party License Texts

本目录保存公开快照与桌面构建产物涉及的第三方许可证原文。组件版本、用途与许可证标识汇总见根目录 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。本目录不构成法律意见。

## 目录说明

- `backend/`：来自验证环境 `/opt/ensp-clone/.venv`（Python 3.14.4）的 `clone/requirements.lock.txt` 中 20 个运行时组件的许可证文本，以及 `requests` 的 `NOTICE`。文本从已安装包的 `*.dist-info` 元数据原样复制。
- `desktop/`：来自桌面端验证环境（Python 3.14.6）`desktop/requirements.txt` 中组件、Python 3.14 与 Tcl/Tk 8.6 的许可证文本。`pyte` 使用 LGPL-3.0，因此同时提供 `LGPL-3.0.txt` 与它引用的 `GPL-3.0.txt`。
- `desktop/sources/pyte-0.8.2/`：`pyte` 0.8.2 的完整 Python 源码（取自验证环境已安装的对应版本包，未修改），附 `SHA256SUMS`；用于 LGPL-3.0 的对应源码提供与替换构建。
- `../clone/web/vendor/`：`@xterm/xterm@5.5.0` 与 `@xterm/addon-fit@0.10.0` 的 MIT 许可证随文件保存为 `xterm-5.5.0.LICENSE.txt` 和 `addon-fit-0.10.0.LICENSE.txt`。版本与上游文件已通过 SHA-256 核对（见 `THIRD_PARTY_NOTICES.md`）。

## 分发与 LGPL 说明

- **源码仓库**：保留本目录、`THIRD_PARTY_NOTICES.md` 与 `clone/web/vendor/` 中的许可证文件，不要删除版权与许可声明。
- **桌面单文件可执行程序**：`desktop/eNSP-Clone.spec` 会把 `THIRD_PARTY_NOTICES.md` 与本目录（含 `pyte` 源码）打包到可执行程序的 `licenses/` 资源目录；程序内“工具 → 许可证与第三方声明...”可查看全文，并可用“导出全部（含 pyte 源码）...”导出为文件；也支持无界面导出命令 `eNSP-Clone.exe --export-licenses=<目录>`（或 `--export-licenses <目录>`）。源码构建时这些文件来自仓库根目录。
- **离线安装包**：`installer/build_offline_zip.py` 会在离线 ZIP 顶层附带 `THIRD_PARTY_NOTICES.md` 与 `THIRD_PARTY_LICENSES/`；离线安装包中的桌面可执行程序本身也包含同一许可证包。`pyte` 0.8.2 以 LGPL-3.0 授权，桌面端未修改其代码，仅通过 Python 导入使用。
- **替换/重链接 pyte**：`pyte` 是纯 Python 库。可修改本目录 `desktop/sources/pyte-0.8.2/` 中的源码或使用自己的修改版，然后设置环境变量 `ENSP_PYTE_SOURCE` 指向包含 `pyte/` 包的目录（或直接指向 `pyte` 包目录），执行 `desktop\build.bat` 重新构建。`desktop/eNSP-Clone.spec` 会把该路径加入 PyInstaller 模块搜索路径，生成包含修改版 `pyte` 的可执行程序。发布修改版时需遵守 LGPL-3.0 的源码提供与声明要求。此说明不构成法律意见，正式对外发布前建议由项目负责人或法务确认最终发行方式。

## 来源与更新

- 安装包许可证文本直接取自对应版本的 `*.dist-info` / Python 安装目录；请勿手工改写许可证正文。
- 新增或升级依赖时，应同步更新 `THIRD_PARTY_NOTICES.md` 与本目录中的许可证文件。
