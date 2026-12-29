---
name: wechat-thought-review
description: >-
  从本地微信聊天记录（支持个人群聊、私聊好友、情侣/夫妻对话、家人群、同事与上下级沟通）中安全提取、定量统计
  并生成「年度/阶段思想演变或关系沟通深度复盘报告」的全自动引导工作流；v2.0 新增全模态图片高清解密（含 V2 `.dat` 与高清 `wxgf`）、
  语音条导出与本地离线转写、零成本 macOS Apple Vision 截图 OCR 及离线交互式回忆相册 `timeline.html`。
  内置环境诊断、@canghe_ai/wechat-cli 安装与初始化引导、macOS 完全磁盘访问权限（TCC）排障、
  只读数据库镜像防锁死同步、多会话/多账号/双人互动按月高信号切片脚本与反鸡汤复盘提示词库。
  触发场景：用户要求提取微信聊天记录、导出微信图片或语音条、把语音转文字做复盘、生成聊天回忆相册、
  复盘自己在微信群的发言与思想变化、复盘和伴侣/家人/同事/上下级的聊天记录与沟通模式、
  做个人年度微信复盘、配置 wechat-cli（常被口误记作 wxcli），或直接把本 Skill 文件夹交给 AI 要求照着跑。
---

# 微信发言与思想演变深度复盘（Agent 执行指南）

本 Skill 面向 AI 编程助手（Antigravity、Claude Code、Codex、Cursor、OpenClaw 等）。当你接到用户的微信聊天记录提取或年度/阶段思想复盘请求时，**严格按以下 6 个阶段顺序执行**，不要跳步，不要手写临时正则替代内置脚本。

> 权属声明与致谢：本工作流调用的底层工具 `@canghe_ai/wechat-cli`（`wechat-cli`）**并非本项目开发**，其版权与开源维护归原作者 **苍何大佬** 所有（https://github.com/huohuoer/wechat-cli ，Apache-2.0 License）。特此向苍何大佬表达感谢；本 Skill 仅提供上层安全只读镜像封装、权限引导、定量切片与思想复盘提示词流程。

脚本位置：
- 核心文本提取与定量切片：`scripts/wechat_mirror_extract.py`（纯 Python 3.10+ 标准库，零第三方依赖）。
- 全模态图片/语音导出、本地 OCR/ASR 与离线相册（v2.0 按需启用）：`scripts/wechat_media_export.py`（可选依赖 `pycryptodome`、`zstandard`、`ffmpeg`、`pilk`）。
配套参考文档：
- 环境配置与常见故障排障：`references/setup-and-troubleshooting.md`
- 全模态图片/语音导出、OCR 与回忆相册指南：`references/media-export-guide.md`
- 分阶段阅读与反鸡汤报告提示词库：`references/analysis-prompts.md`
- 可自定义行业主题词典模板：`references/themes-example.json`

---

## 铁律（开始前必须遵守）

1. **绝不直连活微信数据库查询**：永远通过 `scripts/wechat_mirror_extract.py sync` 把加密数据库只读镜像到隔离目录后再查询，避免与运行中的微信客户端争抢锁或损坏数据。
2. **绝不泄露密钥与隐私**：
   - 严禁读取、打印、总结或外发 `~/.wechat-cli/all_keys.json` 的任何内容；
   - 提取、镜像同步与定量计算全部在本机离线完成，严禁将 `raw_messages.jsonl` 或 `slices/` 推送到 Git 仓库、网盘或未知第三方服务；仅在用户确认后将其送入用户主动选用的模型进行分析（如涉及公司商业机密或极度私密对话，先用本地脚本批量脱敏人名/公司名或改用本地模型）。
3. **绝不脑补缺失数据**：新电脑本地数据库往往只保留首次登录之后的记录。一切结论必须以脚本输出的 `observed_span`（真实最早/最晚时间戳）为边界，严禁对无数据月份编造走势。
4. **绝不硬塞全量原始日志进上下文**：聊天记录动辄数千上万条，必须严格走「Python 定量统计 + 按月高信号切片 -> 分阶段阅读 -> 汇总成文」两段式漏斗。
5. **反鸡汤、反汇报腔**：复盘报告面向用户本人私下照镜子，不是公开自我表扬稿。每条核心判断必须绑定具体日期的原话引文和定量指标，敢于指出言行反差、盲点与自欺。

---

## Phase 0：一次性收敛需求（如用户已说明则跳过追问）

检查用户提问里是否已经明确以下 4 项；若缺失，用极简清单一次问清，不要分多轮碎问：

1. **复盘场景与目标会话**（支持两类核心模式，不限于微信群）：
   - **模式 A｜个人思想演变**：一个或多个微信群（如核心大群 vs 小圈子群），聚焦“我自己”的发言轨迹、前后场反差与大号小号对照；
   - **模式 B｜关系与沟通复盘**：私聊好友或家庭/工作小群（**情侣、夫妻、父母/家人群、挚友、同事、上下级**），保留双方或多人完整来回对话，洞察沟通密度、主动权、情绪触发点与隐性消耗。
2. **发言人筛选方式**：
   - 模式 A：确认自己的微信昵称、群内备注名、是否包含小号（默认匹配用户主号与 `我`）；
   - 模式 B：**默认不传 `--account`**，保留对话双方或全部成员的完整上下文，由脚本自动按发言人统计发言占比、均长、深夜比例。
3. **时间范围**：默认「今年 1 月 1 日至今」或用户指定的近 N 个月。
4. **特殊路径判断**：如果用户说「我已经用别的工具导出了 `.txt` / `.csv` / `.jsonl`」，**跳过 Phase 1 和 Phase 2**，直接在 Phase 3 调用 `parse-txt` 子命令。

---

## Phase 1：环境诊断与零门槛初始化

执行诊断命令（把 `<SKILL_DIR>` 替换为本 Skill 实际路径）：

```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" doctor
```

读取返回的 JSON 字段，按状态机严格分支处理：

| 诊断状态 | 你的动作 |
|---|---|
| `ready_to_sync == true` | 直接进入 **Phase 2**。 |
| `node_installed == false` | 告知用户需先安装 Node.js（>=14），提供 `brew install node` 或官网下载链接，等待用户完成后重跑 `doctor`。 |
| `wechat_cli_installed == false` | 说明我们将安装苍何大佬开源的底层工具（若用户口误说 `wxcli`，礼貌澄清正确名称），征得同意后执行安装：macOS arm64 优先 `npm install -g @canghe_ai/wechat-cli`，Windows / Linux / Intel Mac 优先 `pip install wechat-cli`（要求 Python >= 3.10）。 |
| `config_exists == false` 或 `keys_file_exists == false` | 提示用户确保桌面版微信已打开并登录，随后运行 `wechat-cli init`（macOS / Linux 通常需 `sudo wechat-cli init`，并留意上游 `huohuoer/wechat-cli` 标注的桌面微信版本上限如 `WeChat <= 4.1.8.100`）；详细排错参见 `references/setup-and-troubleshooting.md`。完成后重跑 `doctor`。 |
| `db_dir_readable == false` 且 `os == "Darwin"` 且 `db_dir_status` 含 `permission_denied` | **命中 macOS TCC 容器保护**。立刻执行 `python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" doctor --open-fda` 为用户打开「系统设置 -> 隐私与安全性 -> 完全磁盘访问权限」，明确告知用户开启当前运行你的应用（如 Antigravity / Cursor / Terminal / iTerm2）开关，并提醒系统可能提示重启应用。**在此暂停，等待用户回复「好了」再继续**。切勿徒劳尝试 `sudo`（macOS TCC 对 `root` 同样拦截）。 |

---

## Phase 2：只读镜像同步与精准锁定群 ID / 账号名

1. **同步最新数据库到安全镜像**（首次或用户明确要看今天最新聊天时加 `--force`）：

```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" sync --force
```

若返回 `permission_denied`，回到 Phase 1 的 macOS TCC 分支处理。

2. **检索目标会话与真实 ID**（私聊好友与群聊均可检索，群聊可加 `--groups-only`）：

```bash
# 搜索全部会话（同时包含私聊好友与群聊，适合情侣/夫妻/同事/上下级/家人群）
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" discover --query "<好友备注或群名关键词>"

# 仅搜索群聊
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" discover --groups-only --query "<群名关键词>"
```

3. **如为群聊且只提取本人发言，检索群内目标成员昵称**（同时查清大号、小号、群备注名；私聊关系复盘可跳过此步）：

```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" discover --chat "<上一步拿到的username>" --member-query "<用户昵称关键词>"
```

若存在重名群或疑似多个账号，把候选 `chat` / `username` 和 `display_name` 列出让用户确认后再提取；若唯一且明确，直接进入 Phase 3。

---

## Phase 3：全量提取、定量分析与按月高信号切片

选定一个本地工作目录（例如 `./wechat-review-output`，注意不要放在需要公开推送的仓库根目录；脚本会自动在输出目录写入 `.gitignore` 忽略 `raw_messages.jsonl` 和 `slices/`）。

可选：如果用户的职业/关注领域与默认 6 大通用主题偏差较大，先基于 `references/themes-example.json` 为用户定制一份临时 `themes.json` 再传入 `--themes-json`。

### 路线 A：从微信镜像直接提取（标准流程）

**模式 A（个人群聊思想演变，过滤本人主号/小号）：**
```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" extract \
  --chat "主群=<chatroom_id_1>" \
  --chat "副群=<chatroom_id_2>" \
  --account "大号=<主号昵称>,我" \
  --account "小号=<小号昵称>" \
  --start-date "2026-01-01" \
  --end-date "2026-12-31" \
  --output-dir "./wechat-review-output"
```

**模式 B（情侣/夫妻/家人群/同事/上下级关系复盘，省略 `--account` 保留双方完整对话）：**
```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" extract \
  --chat "对话对象=<好友username或家人群id>" \
  --start-date "2026-01-01" \
  --end-date "2026-12-31" \
  --output-dir "./wechat-review-output"
```

### 路线 B：从已导出的 `.txt` / `.csv` / `.jsonl` 离线解析（替代流程）

```bash
python3 "<SKILL_DIR>/scripts/wechat_mirror_extract.py" parse-txt \
  --input "主群=/path/to/export.txt" \
  --account "大号=<主号昵称>,我" \
  --start-date "2026-01-01" \
  --output-dir "./wechat-review-output"
```

### 提取后必查项

执行完后检查标准输出的 JSON 清单，并阅读 `<output-dir>/quant_summary.md`：
1. 检查 `warnings` 列表：若某月触发 `--month-limit` 截断告警，说明该群当月极其活跃，调大 `--month-limit 60000` 重跑。
2. 记下 `observed_span` 的真实起止日期（如实际从 7 月开始，则在最终报告开篇显著标注「本机可观测范围」）。
3. 检查 `slices/` 目录生成了哪些 `month_YYYY-MM.txt` 切片及字符规模。若用户仅做纯文本复盘，直接进入 Phase 4；若用户明确希望**同时导出图片、语音条、离线语音转写、截图 OCR 或离线回忆相册 `timeline.html`**，继续执行下方 **Phase 3B**。

---

## Phase 3B（可选）：全模态升级——导出高清图片、语音条转写、截图 OCR 与离线回忆相册

当用户提出「把语音条也导出来 / 顺便存下这一年的图片 / 帮我把语音转文字和截图文字也算进复盘 / 做一个可点击回看的回忆相册」时执行本阶段（详细原理与排障见 `references/media-export-guide.md`）：

1. **运行全模态就绪诊断**：
```bash
python3 "<SKILL_DIR>/scripts/wechat_media_export.py" media-doctor
```
   - 若缺 `pycryptodome` / `zstandard` / `ffmpeg`，征得用户同意后按 `next_actions` 安装；
   - **语音库密钥补齐与防覆盖铁律**：若 `media_voice_db_key_present == false`：
     - **严禁在新版微信上盲目跑 `sudo wechat-cli init --force`**（微信 `>= 4.1.9` 会返回 `0 个密钥` 并清空已有密钥文件）；
     - **macOS 微信 `4.1.9–4.2.x` 首选安全增量命令**：在微信已登录并确保打开过语音库后，运行 `python3 "<SKILL_DIR>/scripts/wechat_media_export.py" scan-keys-macos --gui-auth`（基于 32 字节周期 XOR 掩码反推，自动先备份 `all_keys.json` 再只增不删合入缺失密钥，详见 `references/media-export-guide.md`）；
     - 若为微信 `<= 4.1.8.100`，先备份 `all_keys.json` 再点播 1 条语音并运行 `sudo wechat-cli init --force`；若用户只要高清图片与 OCR，直接加 `--no-voices` 跳过。
   - 若 `silk_decoder == null`，告知用户安装 `pip install pilk` 可将微信语音直接转为 `.mp3` 播放与转写（不装也会保留原始 `.silk`）。

2. **在同一输出目录执行全模态导出与自动合流**：
```bash
python3 "<SKILL_DIR>/scripts/wechat_media_export.py" export-media \
  --chat "对话对象=<chat_username_or_chatroom_id>" \
  --start-date "2026-01-01" \
  --end-date "2026-12-31" \
  --output-dir "./wechat-review-output" \
  --ocr auto \
  --transcribe auto \
  --max-images 300 \
  --max-voices 300
```
   - 模式 A（个人群聊复盘）传入与 Phase 3 相同的 `--account` 参数；模式 B（情侣/夫妻/家人/同事双人复盘）省略 `--account` 保留双方完整图片与语音。
   - 完成后会生成受 `.gitignore` 自动保护的 `images/`、`voices/`、`media_manifest.jsonl`、`slices_multimodal/month_YYYY-MM.txt`（已按时间线融合文字 + `[语音 Xs 转写]` + `[图片OCR]`）以及可直接用浏览器双击打开的离线记忆时间轴 **`timeline.html`**。
   - **进入 Phase 4 时，改用 `slices_multimodal/month_YYYY-MM.txt` 替代纯文本 `slices/`**，让分析把语音里的真实语气和截图里的信息一并纳入。

---

## Phase 4：分阶段零偏见深度研读

阅读 `references/analysis-prompts.md`，把 `slices/month_YYYY-MM.txt` 按时间均匀切成 **2 到 4 个连续窗口**（建议每 2–3 个月一个窗口）。

- **如果你所在环境支持并行只读子 Agent**（推荐）：
  为每个时间窗口并行派发一个独立阅读子 Agent，注入 `references/analysis-prompts.md` 中的**模板 A（分阶段零偏见阅读器）**。每个子 Agent 只读自己负责月份的切片 + `quant_summary.md`，返回结构化的证据笔记（含真实时间戳原话、认知拐点、焦虑/兴奋源、前后场差异、言行反差候选）。
- **如果当前环境不支持子 Agent**：
  按时间顺序逐窗口读取切片，每读完一个窗口把结构化证据笔记写入 `<output-dir>/notes_window_<k>.md`，再读下一窗口，防止单轮塞入过多原文导致遗忘和幻觉。
- **若用户同时提供了大号+小号，或多群（大群 vs 小圈子）**：
  额外执行一次 `references/analysis-prompts.md` 中的**模板 B（人格与前后场对照器）**，挖掘不同面具下的真实自我。
- **若用户选择的是模式 B（情侣/夫妻/家人群/同事/上下级关系对话复盘）**：
  在 Phase 4–5 改用 `references/analysis-prompts.md` 中的**模板 E（关系与沟通模式深度复盘器）**，重点分析双方互动节律、高频冲突导火索、回避信号与“我自己这边可先调整的 4 个具体沟通动作”，严禁站队拱火或替对方下道德判决，并提醒用户注意语音/通话等非文字媒介可能造成的统计偏差。

---

## Phase 5：合成反鸡汤复盘报告与交付核验

结合 `quant_summary.md` 和所有窗口的阶段证据笔记，严格按照 `references/analysis-prompts.md` 中的**模板 C（终版思想演变报告合成规范）**撰写完整 Markdown 报告，保存到用户指定目录（默认中文文件名，如 `<output-dir>/2026年微信发言与思想演变深度复盘报告.md`）。

交付前逐项核对：
- [ ] **数据诚实**：开篇明示实际观测时间跨度、样本总量、涵盖的群与账号，未对无记录月份做任何推测。
- [ ] **证据锚定**：每个阶段判断、每个盲点解剖至少附带 2 条带 `[YYYY-MM-DD HH:MM]` 时间戳的真实原话（尽量保留用户本人的原汁原味语气，不替用户润色成书面腔）。
- [ ] **有痛感、无鸡汤**：对照 `references/analysis-prompts.md` 末尾的反 AI 腔红线清单，删掉「双向奔赴、认知跃迁、破局、赋能、长期主义」等廉价套话，确保「盲点与言行反差」和「给下一年的 5 条不讨喜提醒」能扎中真实习惯。
- [ ] **隐私与空间收口**：在回复末尾明确告知用户——所有原始聊天记录、解密图片/语音、离线相册 `timeline.html` 与数据库镜像均仅存在本机路径，已自动写入 `.gitignore` 防误提交；镜像目录会占用与原微信本地数据相当的磁盘空间，若后续不再需要同步，可将 `~/.wechat-thought-review/mirror` 与 `raw_messages.jsonl` 移至废纸篓释放空间。
