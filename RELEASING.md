# 发布流程 / Releasing

本文面向维护者，说明 eNSP Clone 发布前检查、产物验证、许可证合规与公开发布边界。项目源码已公开于 [GitHub 仓库](https://github.com/CelesteCN/eNSP-Clone)，当前仅公开源码；正式二进制发布仍在准备中：最终二进制发布决定、pyte LGPL 合规意见、干净 Windows 11 安装/卸载回归与外部设备证据缺口由项目负责人确认，维护者不得自行签收未验证项。

## 1. 基本原则

- 只从干净、经过审计的公开快照发布；绝不推送包含内部报告、个人路径、命令树/帮助快照、原始 Golden Session 证据、设备镜像或旧历史的私有仓库。
- 不降低兼容性门禁阈值，不把 synthetic 样本、阶段性豁免或型号映射候选写成真实验证通过。
- 第三方许可证原文、pyte 对应源码与版权声明必须随发布物保留；不要删除或手工改写许可证正文。
- 变更需小步提交并说明测试结果；设备兼容性证据按 [`docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md`](docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md) 提交与复核。

## 2. 发布前检查

在干净检出中依次运行：

```bash
python3 tools/run_tests.py --ui
python3 tools/check_public_docs.py
python3 tools/check_github_metadata.py
python3 tools/check_distribution_compliance.py
python3 tools/security_scan.py
```

- `run_tests.py --ui`：语法、依赖边界、公开文档、分发合规、离线 Profile 同步、治理/命令树门禁（完整私有仓库）与桌面单元/界面冒烟；公开快照中缺少私有数据时对应门禁会明确跳过，不应把跳过写成通过。
- `check_public_docs.py`：公开文档相对链接、必需文件与 xterm.js vendor 文件 SHA-256。
- `check_github_metadata.py`：Issue Forms 字段/ID/标签、CI 工作流 job/步骤、Dependabot 更新项、PR 模板与 `SECURITY.md` 结构检查。
- `check_distribution_compliance.py`：第三方许可证包完整性、pyte 0.8.2 源码哈希、PyInstaller 与离线打包脚本配置。
- `security_scan.py`：高置信度密钥、令牌与私钥扫描；必须 0 命中。
- 额外确认：`git status --short` 干净；`git log` 不包含私有历史；公开快照中 0 敏感路径/凭证命中。

## 3. 构建并验证桌面程序

```bat
cd desktop
build.bat
```

构建后验证冻结可执行程序能够读取全部许可证并完成无界面导出（需要 Windows 环境与构建产物）：

```bash
python3 tools/verify_release_artifacts.py --desktop-exe desktop/dist/eNSP-Clone.exe
```

- 该命令运行冻结 exe 的 `--export-licenses=<临时目录>`，核对 51 个许可证/源码文件与仓库逐字节一致。
- 程序内“工具 → 许可证与第三方声明...”应显示完整文件列表与底部“导出全部（含 pyte 源码）...”“关闭”按钮；发布前建议实际打开对话框确认布局与导出按钮可见。
- 修改 pyte 时，保留未修改源码与许可证，并按 [`THIRD_PARTY_LICENSES/README.md`](THIRD_PARTY_LICENSES/README.md) 使用 `ENSP_PYTE_SOURCE` 重新构建。

## 4. 构建并验证离线安装包

离线交付物由 `installer/build_payload.py`（或 `installer/patch_payload.py` 更新桌面 exe 条目）生成 payload，再由 `installer/build_offline_zip.py` 生成单一离线 ZIP。离线 ZIP 顶层必须包含：

- `eNSP-Clone-Setup.exe`、`eNSP-Clone-Payload.dat`、`安装说明.txt`
- `THIRD_PARTY_NOTICES.md`
- 完整 `THIRD_PARTY_LICENSES/` 目录（含 pyte 0.8.2 对应源码与 `SHA256SUMS`）

验证命令（示例路径按实际产物替换）：

```bash
python3 installer/build_offline_zip.py --launcher <Setup.exe> --payload <Payload.dat> \
  --readme installer/OFFLINE_INSTALL_README.txt --notices THIRD_PARTY_NOTICES.md \
  --licenses-dir THIRD_PARTY_LICENSES --out <离线 ZIP>
python3 tools/verify_release_artifacts.py --zip <离线 ZIP> --full \
  --setup-local <Setup.exe> --payload-local <Payload.dat>
```

另须执行：

1. 在空临时安装目录运行安装器 `--dry-run --install-dir=<临时目录>`，确认 11 个 payload 条目完整校验通过且不写入系统配置。
2. 在干净 Windows 11 x64 环境按离线说明完整执行安装、重启续跑（如触发）、后端自检、桌面启动、设备启停、卸载与重新安装；重要：`--dry-run` 不能替代真实安装/卸载回归。保持目标环境离线，确认不访问外网。
3. 核对卸载后临时安装目录清理、快捷方式/注册表清理、`.wslconfig` 按规则恢复或保留、用户拓扑/抓包/设置默认保留。
4. 禁止把包含私有后端数据、设备镜像或内部产物的离线安装包上传到公开仓库；发布包仅按负责人决定交付。

## 5. 许可证与合规

- 项目自身许可证见 [`LICENSE`](LICENSE)；第三方组件与版本见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
- 依赖升级或新增时同步更新 `clone/requirements.lock.txt` / `desktop/requirements.txt`、`THIRD_PARTY_NOTICES.md` 与 `THIRD_PARTY_LICENSES/`，并重新执行分发合规检查。
- `pyte` 使用 LGPL-3.0：发布物须保留其许可证全文、未修改源码与可替换构建说明；最终分发方案由项目负责人或法务确认。本仓库文档不构成法律意见。

## 6. 公开仓库与 GitHub 设置

- 公开仓库应包含干净单提交历史（orphan 快照），不得包含旧历史或私有证据；具体白名单/审计由维护者使用私有发布工具执行。
- 建仓后确认：Issues 开启、Private vulnerability reporting 开启、Dependabot 开启、分支保护要求 CI 通过，并创建标签 `compatibility`、`bug`、`enhancement`。
- 验证 GitHub Issue Forms 渲染、Pull Request 模板、`SECURITY.md` 私密报告入口与首次 GitHub Actions 运行；若 runner 环境差异需要调整 CI，修改后重新运行完整测试。
- 维护者账号、`CODEOWNERS` 与安全联系渠道应使用真实账号，不写占位符或虚假联系方式。

## 7. 发布说明与状态披露

发布说明至少包含：

- 版本/提交、支持的 Windows 11 x64 与 Python 3.14 构建环境、安装与卸载方式；
- 已知限制：真实设备兼容性未验证项、阶段性豁免（DEF-010 / ADR-014 / W-002），其中 AirEngine 9700 仍未验证、USG6306F 到 USG6000F 的映射仍待确认；M7 状态与门禁结果如实披露；
- 公开仓库不包含命令树/帮助/规格/原始 Golden Session 证据、设备镜像或厂商专有文档，使用者需在合法授权范围内自行准备；
- 安全报告方式（[`SECURITY.md`](SECURITY.md)）与社区行为准则（[`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)）。

## 8. 发布后

- 保存最终公开快照、安装包与校验和归档，确认 GitHub Actions 与安全报告渠道可用；
- 不在公开 Issue/Release 中粘贴密钥、个人路径、未脱敏日志、设备镜像或未授权证据；
- 设备证据补齐或映射裁定变更时，按证据标准复核并更新 Profile/治理记录，不得绕过门禁。
