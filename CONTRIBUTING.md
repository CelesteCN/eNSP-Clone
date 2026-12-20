# 参与贡献 / Contributing

感谢你愿意改进 eNSP Clone。本项目是一个独立的 Windows 桌面网络仿真实验项目，不隶属于华为，也不分发厂商固件、设备镜像或受限制的完整命令树/原始 Golden Session 证据。

## 行为准则与安全

- 参与本项目即表示同意遵守 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)。
- 发现安全漏洞时**不要创建公开 Issue**，请按 [`SECURITY.md`](SECURITY.md) 使用 GitHub Security Advisories 私密报告。
- 请勿在 Issue、PR、日志、提交或附件中包含密码、Token、密钥、个人路径、真实设备序列号、抓包隐私数据、固件镜像或来源不明的素材。

## 可以贡献什么

- **设备兼容性证据**：按 [`docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md`](docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md) 提交脱敏摘要、元数据与哈希；原始设备日志与命令树数据按维护者要求通过私密渠道提交，不进入公开仓库。可使用 `.github/ISSUE_TEMPLATE/device-compatibility.yml`。
- **CLI 行为问题**：使用 `.github/ISSUE_TEMPLATE/cli-bug.yml` 报告 View、命令、预期/实际回显、缩写/帮助/参数校验差异。
- **桌面端、安装器与运行时缺陷**：使用 `.github/ISSUE_TEMPLATE/cli-bug.yml` 或新建 PR，说明 Windows 版本、WSL2、QEMU/Docker 环境与复现步骤。
- **功能建议与文档改进**：使用 `.github/ISSUE_TEMPLATE/feature-request.yml`。
- **代码与测试**：欢迎修复缺陷、增强测试与可移植性，不要降低既有验证标准。

## 开发环境

### 桌面端（Windows 11 x64，主目标）

开发验证环境：Python 3.14、Windows 11。依赖已锁定在 `desktop/requirements.txt`：

```bat
cd desktop
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
build.bat
```

桌面端源码与资源生成脚本位于 `desktop/`；图标/光标由 `desktop/make_*.py` 确定性生成，修改资源时请重新运行对应脚本并检查 diff。

### 后端（WSL2 / Linux）

后端必须在 Docker 守护进程所在 Linux 内核中以 root 运行以创建容器网络。开发验证环境为 Python 3.14；完整运行时依赖见 `clone/requirements.lock.txt`：

```bash
cd clone
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
```

仅改文档/源码时无需启动 WSL 或设备镜像；需要完整命令树/设备测试时，请自行从合法来源准备镜像与数据。

## 测试与检查

在仓库根目录运行统一入口（自动检测当前仓库包含哪些测试与数据）：

```bash
python tools/run_tests.py          # 语法、依赖边界、Profile 同步、可用测试
python tools/run_tests.py --ui     # 额外运行桌面端界面冒烟（需桌面依赖/显示环境）
python tools/security_scan.py      # 高置信度密钥/令牌/私钥扫描
```

完整私有仓库中还应运行：

```bash
python clone/vrp_cmdtree/tests/test_all.py
python tools/check_governance_docs.py
python tools/check_profiles.py
```

说明：

- 当前公开仓库按项目负责人决定不包含命令树/帮助/规格/Golden 原始证据，部分测试与门禁在公开快照中会自动跳过；不要在公开 PR 中添加这些受限数据。
- `python tools/golden_session.py --gate` 当前因 DEF-010（AirEngine 9700 未验证、USG6000F/USG6306F 映射待确认，ADR-014 / W-002 阶段性豁免）仍报告机检 5/7、严格 real-image 4/7、`INCOMPLETE` 且退出码 1。这是真实证据缺口，提交 PR 时请如实说明结果，**禁止修改阈值或把 synthetic 样本写成真实验证来让门禁变绿**。
- 修改 `clone/app/profiles.json` 后运行 `python tools/sync_offline_profiles.py --write` 同步离线 Profile，再运行 `python tools/run_tests.py`。

## 提交与 PR 规范

- 小步提交、单一主题；提交信息说明原因与验证结果。
- 不强制 CLA；欢迎使用 `git commit -s`（DCO `Signed-off-by`）但不作强制要求。
- 不要提交生成物或本地文件：包括 `.venv/`、`work/`、`dist/`、`export/`、备份、日志、PDF、ZIP、镜像、个人配置或 IDE 缓存。
- 不修改既有 M0–M8 治理记录、兼容性结论或 Golden Session 门禁来回避失败；如需变更兼容性口径，请单独提交 Issue 并由维护者裁定。
- 新增代码需带必要测试；涉及命令行为时补充对应视图/negative 用例；涉及桌面资源时通过生成脚本产出。
- PR 请填写 `.github/PULL_REQUEST_TEMPLATE.md` 检查清单。

## 许可证

贡献内容按项目根目录 [`LICENSE`](LICENSE) 的 MIT License 授权提交。第三方组件许可见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)，许可证原文见 [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/README.md)；请勿贡献来源不明或许可证不兼容的代码/素材。

## 沟通与响应

- 通过 GitHub Issues 讨论功能与缺陷；安全/行为准则问题按 `SECURITY.md` / `CODE_OF_CONDUCT.md` 走私密渠道。
- 维护者以 best-effort 方式响应，目前不承诺固定 SLA；维护者 GitHub 账号为 [@CelesteCN](https://github.com/CelesteCN)，公开仓库地址为 [CelesteCN/eNSP-Clone](https://github.com/CelesteCN/eNSP-Clone)。
