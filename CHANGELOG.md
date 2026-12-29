# Changelog

## v2.0.0 (2026-12-29)

### 重大新增：全模态媒体导出、4.1.9–4.2.x 增量取钥、长截图分块 OCR 与离线回忆相册
- **新增 `scripts/wechat_media_export.py`（独立于零依赖文本引擎，按需启用）**：
  - **macOS 微信 `4.1.9–4.2.x` 安全增量取钥（`scan-keys-macos`）**：针对微信 4.1.9+ 将内存密钥改为 32 字节周期 XOR 掩码保护（导致旧工具扫出 0 密钥）的痛点，内置掩码反推扫描器（算法致谢 `zhuobichen/weflow-cli` MIT 协议）+ 首页 AES-256-CBC 验真，强制先备份 `all_keys.json` 再只增不删合并，秒级解锁 `message/media_0.db` 等全部已加载分库。
  - **微信 4.x 高清图片一对一精准导出**：支持旧版 XOR、V1、V2 `.dat`（直接从本地 `app_data/net/kvcomm` 的 `key_<uin>_*` / `monitordata_<uin>_*` 零内存扫描推导密钥），通过 `hardlink/hardlink.db (image_hardlink_info_v4)` 实现消息与磁盘 `.dat` 精准映射，并支持 `--hd-only` 与 `--newest-first`。
  - **突破腾讯私有 `wxgf` 高清解码**：自动定位 HEVC VPS (`0x40 0x01`) 提取 Annex-B 码流并交由本地 `ffmpeg` 还原全尺寸高清 JPEG/PNG，内置 `_t.dat` 缩略图无缝回退机制。
  - **语音条导出与本地离线转写**：解密镜像 `message/media_0.db`（含 `-wal` 合并），按 `Msg.server_id == VoiceInfo.svr_id` 提取 SILK v3 音频并转换为通用 `.mp3`（支持 `pilk` / `pysilk` / `silk_v3_decoder`），可选调用本地 `coli` (SenseVoice，附带情绪标签) 或 `whisper` 零上传离线转文字。
  - **macOS 原生 Apple Vision Revision3 长截图分块 OCR + 清晰度硬门禁**：对 `h > w * 2.2` 的超长手机截图自动纵向分块识别与去重拼接，按置信度（`>= 0.55`）过滤噪点，默认跳过低清缩略图防止糊字乱码污染复盘语料。
  - **全模态复盘合流与单页离线回忆相册 (`timeline.html`)**：将文字、`[语音 Xs 转写]`、`[图片OCR]` 按时间线拼入 `slices_multimodal/month_YYYY-MM.txt`，并生成带语音内联播放器、大图弹窗灯箱、清晰度与置信度徽章、月份跳转、类型筛选与全文实时搜索的单页离线相册。
- **新增 `references/media-export-guide.md`** 与 `SKILL.md` **Phase 3B** 指南，内置 `media-doctor` 诊断、`scan-keys-macos` 指南及增量 `.gitignore` 隐私防护；同步在 `NOTICE` 中规范致谢 `huohuoer/wechat-cli` 与 `zhuobichen/weflow-cli`。
- **新增全覆盖合成二进制单元测试 `scripts/test_wechat_media_export.py`**（覆盖 XOR/V1/V2、`kvcomm` 推导、`wxgf` HEVC 提取、SILK 规范化、32 字节 XOR 掩码反推 + C 源码编译验真、缩略图 OCR 门禁与防 XSS 时间轴生成）。

## v1.1.0 (2026-12-28)

### 新增与优化
- **拓展全场景关系复盘（模式 B）**：不再局限于微信群个人发言，全面支持**情侣/夫妻私聊、父母/家人群、挚友、同事与上下级对话**复盘（省略 `--account` 即可保留双方/多人完整上下文）。
- 定量摘要表新增各发言人**发言占比（`share_pct`）**列，一键看清双人/群聊沟通中的表达比重、均长与深夜分布差异。
- `references/analysis-prompts.md` 新增**模板 E（双人/家庭/职场关系沟通复盘模板）**，强约束“不站队、不拱火、不下道德审判”，聚焦用户自身可调整的具体刹车动作；同步升级模板 D 手机直跑版支持群聊与私聊关系通用。
- 修正上游 `wechat-cli` 仓库链接至 `huohuoer/wechat-cli`，并明确非 macOS arm64 平台优先使用 `pip install wechat-cli`。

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
