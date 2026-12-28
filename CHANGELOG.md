# Changelog

## v1.0.0 (2026-12-28)

### 新增
- 发布标准 Agent Skill：`skills/wechat-thought-review/SKILL.md`，提供 6 阶段确定性状态机，面向 Antigravity、Claude Code、Codex、Cursor、OpenClaw 等 AI 编程助手开箱即用。
- 内置纯 Python 3.10+ 零依赖脚本 `scripts/wechat_mirror_extract.py`：
  - `doctor`：一键诊断 Node、`wechat-cli` 初始化状态与 macOS TCC 完全磁盘访问权限，支持 `--open-fda` 直达系统授权页；
  - `sync`：只读镜像同步微信数据库至私有目录，隔离密钥（`0600`），避免直连活库触发锁冲突；
  - `discover`：按群名或成员昵称精准检索 `chatroom_id` 与大号/小号显示名；
  - `extract`：多群 + 多账号（精确命中优先 + 最长关键词优先，避免大号前缀吞掉小号）按月提取、去重、定量统计与按月高信号切片；
  - `parse-txt`：离线导出文件（`.txt` / `.csv` / `.jsonl`）兜底通道。
- 提供 4 套反鸡汤、证据锚定的思想演变提示词模板与 6 条反 AI 腔自检红线（`references/analysis-prompts.md`）。
- 提供完整的安装配置与高频故障排障手册（`references/setup-and-troubleshooting.md`）与 6 大通用行业主题词典模板（`references/themes-example.json`）。
- 新增合成数据演示样例（`examples/sample-quant-summary.md`、`examples/sample-report-excerpt.md`）与全覆盖单元测试。
- 明确声明 `@canghe_ai/wechat-cli` 归原作者苍何所有（详见 `NOTICE`）。
