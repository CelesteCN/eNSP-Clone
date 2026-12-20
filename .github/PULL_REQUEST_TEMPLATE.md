## 变更说明

- 解决了什么问题：
- 主要改动：
- 关联 Issue：

## 验证

- [ ] 已运行 `python tools/run_tests.py`（需要界面冒烟时加 `--ui`）
- [ ] 已运行 `python tools/security_scan.py`
- [ ] 如具备完整私有数据/私有仓库，已运行相关门禁并如实记录结果（不要通过修改阈值消除失败）
- [ ] 涉及 Profile 时已运行 `python tools/sync_offline_profiles.py --write` 并检查 diff
- [ ] 涉及资源时由 `desktop/make_*.py` 生成并检查 diff

## 合规确认

- [ ] 未包含密钥、Token、密码、个人路径、真实设备序列号或未脱敏抓包
- [ ] 未上传/提交未经授权的固件、镜像、许可证文件或受限制的完整命令树/Golden 原始证据
- [ ] 未把 synthetic 样本或阶段性豁免写成真实设备验证通过
- [ ] 新增/修改第三方内容已核对许可证并更新 `THIRD_PARTY_NOTICES.md`（如需要）

## 兼容性与风险

- 影响范围/潜在回归：
- 已知限制或后续事项：
