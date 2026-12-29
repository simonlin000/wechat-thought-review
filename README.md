# wechat-thought-review

**把一整年的微信聊天记录——无论是行业群发言，还是和伴侣、家人、同事、上下级的私聊对话，乃至发过的图片与语音条——变成一份不写鸡汤、有定量数据、有原话时间戳的深度复盘报告，以及一份可离线播放的年度回忆时间轴相册。**

这是一套专为 **AI 编程助手（Antigravity / Claude Code / Codex / Cursor / OpenClaw 等）** 打造的开源 Agent Skill 与本地工具链。你不需要懂命令行，只需要把这个 Skill 交给你的 AI 助手，它就会一步步引导你完成环境检查、macOS 权限授权、只读镜像同步、多群/多账号定量切片，并用反鸡汤提示词帮你照出一整年真实的认知拐点与言行反差。

> **重要权属声明与致谢**：本工作流底层调用的微信本地查询工具 [`@canghe_ai/wechat-cli`](https://github.com/huohuoer/wechat-cli) **并非本项目开发**，其版权与维护归原作者 **苍何大佬** 所有（Apache-2.0 协议）。本项目不打包、不修改其二进制文件，仅作为上层开源 Skill、只读镜像安全封装、定量切片脚本与复盘提示词工作流。特此向苍何大佬表达诚挚感谢，强烈建议大家顺手去原仓库点个 Star：[github.com/huohuoer/wechat-cli](https://github.com/huohuoer/wechat-cli)。

---

## 为什么这套工作流比「直接把聊天记录粘给大模型」靠谱？

1. **安全不锁死微信**：不让 CLI 直接读运行中的活数据库，先以只读方式通过 `rsync` / `robocopy` 同步到本地隔离镜像目录（`~/.wechat-thought-review/mirror`）再解密查询，密钥文件强制 `0600` 权限且永不打印。
2. **小白也能一路跑通**：内置 `doctor` 环境自检与 macOS TCC（完全磁盘访问权限）自动引导——碰到 `Operation not permitted` 时，Agent 会直接帮你弹出系统授权窗口并停下来等你勾选，不再陷入无效 `sudo` 死循环。
3. **上下文不炸、数据不瞎编**：先用零依赖 Python 脚本算完确定性定量表（按月密度、纯文本均长、长消息占比、深夜 0–5 点占比、自定义主题词月度矩阵、大号/小号对比），过滤掉表情包和纯水话生成按月高信号切片，再派多阶段独立阅读窗口交叉核验。
4. **专治 AI 鸡汤与汇报腔**：内置 5 套反鸡汤提示词与 6 条反 AI 腔红线，强制每条判断锚定 `[YYYY-MM-DD HH:MM]` 真实原话，专门挖「嘴上说一套、过两周又复发」「大群端着 vs 小群放松」的真实切面。
5. **v2.0 全模态突破（高清图片 + 语音条转写 + 本地截图 OCR + 离线回忆相册）**：
   - **零内存扫描解微信 4.x V2 图片 + 原生高清 `wxgf` 解码**：自动从本地 `kvcomm` 推导 V2 `.dat` 密钥，通过 `hardlink.db` 实现消息到图片一对一精准绑定，原生解析腾讯私有 `wxgf`（HEVC NAL 提取 -> `ffmpeg` 高清还原，带 `_t.dat` 缩略图兜底）；
   - **macOS 微信 `4.1.9–4.2.x` 安全增量取钥（`scan-keys-macos`）**：微信 4.1.9+ 将内存密钥改为 32 字节周期 XOR 掩码保护导致老扫描工具返回 0 密钥。v2.0 内置掩码反推扫描器（算法致谢 `zhuobichen/weflow-cli` MIT 协议），自动备份已有密钥、只增不删，秒级补齐 `media_0.db` 等缺失密钥；
   - **语音条提取 + 本地离线转写**：解密 `media_0.db` 提取 SILK v3 音频并转 `.mp3`（支持 `pilk`），可选本地 `coli` (SenseVoice，自带情绪识别标注) / `whisper` 离线转文字；
   - **macOS 零成本 Apple Vision Revision3 长截图分块 OCR + 清晰度硬门禁**：自动对超长手机截图纵向分块、按置信度过滤噪点，并默认跳过 200px 低清缩略图避免糊字污染复盘语料；支持 `--hd-only` 与 `--newest-first`；
   - **单页离线回忆相册 `timeline.html`**：双击即开，支持语音条内联播放、大图弹窗灯箱、按月跳转、类型筛选以及全文/转写/OCR 实时搜索。

---

## 效果预览（完全脱敏的合成样例）

想先看看跑完长什么样？可以直接点开这两个 100% 虚拟合成样例：
- 定量心跳仪表盘样例：[examples/sample-quant-summary.md](examples/sample-quant-summary.md)
- 反鸡汤思想演变复盘报告节选：[examples/sample-report-excerpt.md](examples/sample-report-excerpt.md)

---

## 工作流全景

```text
活微信数据库 (只读，绝不直接写入或加锁)
        │
        ▼  [Phase 1-2] doctor 诊断 + macOS TCC 引导 + sync 只读镜像
隔离镜像库 (~/.wechat-thought-review/mirror)  ◄── 调用苍何大佬开源的 wechat-cli
        │
        ▼  [Phase 3] discover 锁群ID/昵称 + extract 按月提取与清洗
定量心跳表 (quant_summary.md) + 按月高信号切片 (slices/month_YYYY-MM.txt)
        │  （若已有手动导出的 .txt/.csv/.jsonl，可直接走 parse-txt 离线进入此步）
        ▼  [Phase 3B · 可选全模态] export-media：V2/wxgf高清图片 + SILK语音转MP3/ASR + Apple Vision OCR
全模态时间线切片 (slices_multimodal/) + 离线交互回忆相册 (timeline.html)
        ▼  [Phase 4] 分时间窗口并行/顺序零偏见精读（挂真实时间戳原话）
        ▼  [Phase 5] 反鸡汤终版报告合成 + 6 条反 AI 腔红线核验
个人私密《微信发言与思想演变深度复盘报告.md》 + 可离线回看的 `timeline.html`
```

---

## 30 秒上手：直接扔给你的 AI 助手

### 第一步：获取 Skill（任选一种）

**方式 A：小白零命令行首选（Download ZIP）**
点击本仓库右上角绿色按钮 **Code -> Download ZIP** 下载并解压，把文件夹直接拖进你的 AI 编程助手工作区，让它先读 `skills/wechat-thought-review/SKILL.md` 即可。

**方式 B：使用 `npx skills` 一键安装（已装 Node.js 的开发者推荐）**
```bash
npx skills add simonlin000/wechat-thought-review
```

**方式 C：手动克隆到通用 Agent Skills 目录**
```bash
git clone https://github.com/simonlin000/wechat-thought-review.git
cp -R wechat-thought-review/skills/wechat-thought-review ~/.agents/skills/wechat-thought-review
# 如果使用 Claude Code，也可复制到 ~/.claude/skills/wechat-thought-review
```

---

### 第二步：复制下面任意一句发给 AI

**场景 1：单群全自动配置 + 年度思想复盘（最省心）**
> 请先阅读 `wechat-thought-review` Skill 的 `SKILL.md`，严格按步骤帮我把今年我在微信群「【填你的群名】」里的全部发言提取出来（我的昵称是「【填你的昵称】」），生成一份深度思想演变复盘报告。如果缺工具或差 macOS 权限，请一步步引导我处理。

**场景 2：多群前后场 + 大号小号对照版（自我剖析最狠）**
> 用 `wechat-thought-review` Skill 帮我提取今年我在「【主群名】」和「【小圈子群名】」两个群的聊天记录，账号包含大号「【大号昵称】」和小号「【小号昵称】」。重点分析我这一年的认知拐点、前后场表达差异、大号小号反差和言行不一的盲点，不要写鸡汤。

**场景 3：情侣 / 夫妻 / 家人群 / 同事 / 上下级关系沟通复盘（保留双方完整对话）**
> 按 `wechat-thought-review` Skill 的模式 B，提取今年我和「【填好友备注名或家人群名】」的全部来回聊天记录（不筛选单人，保留双方完整上下文）。帮我算出双方发言占比、长短句和深夜规律，按模板 E 复盘我们这一年的沟通温度变化、高频冲突导火索，以及我自己这边明年可以先改的 4 个具体沟通动作，不要站队拱火。

**场景 4：不连微信数据库，直接分析已导出的 txt / csv / jsonl**
> 按 `wechat-thought-review` 的离线 `parse-txt` 路线，解析我的本地聊天记录文件 `【填入文件路径】`，跑完定量统计与按月切片后，按提示词库给我生成一份不讨喜但真实的复盘报告。

**场景 5（v2.0 新增）：把图片、语音条也一起导出，转文字并生成离线回忆相册**
> 用 `wechat-thought-review` 的全模态流程（Phase 3 + Phase 3B），帮我提取今年我和「【填好友备注名或群名】」的文字、高清图片和语音条。先跑 `media-doctor` 检查环境（如果差语音库密钥就告诉我怎么点播刷新），把语音离线转文字、截图做本地 OCR，合并进复盘报告，并生成一份可以双击回看的离线相册 `timeline.html`。

---

## 开发者命令行速查（不依赖 AI 也能独立运行）

前置环境：Python 3.10+（零第三方依赖），先安装苍何大佬开源的底层工具：macOS Apple Silicon 推荐 `npm install -g @canghe_ai/wechat-cli`（需 Node.js 14+），Windows / Linux / Intel Mac 推荐 `pip install wechat-cli`。

```bash
# 1. 环境与权限诊断（macOS 若被 TCC 拦截自动打开系统完全磁盘访问设置页）
python3 skills/wechat-thought-review/scripts/wechat_mirror_extract.py doctor --open-fda

# 2. 安全只读镜像同步本地微信数据库
python3 skills/wechat-thought-review/scripts/wechat_mirror_extract.py sync --force

# 3. 检索目标群 ID 与群成员准确昵称
python3 skills/wechat-thought-review/scripts/wechat_mirror_extract.py discover --groups-only --query "交流群"
python3 skills/wechat-thought-review/scripts/wechat_mirror_extract.py discover --chat "1234567890@chatroom" --member-query "张三"

# 4. 多群多账号按月提取 + 定量统计 + 高信号切片
python3 skills/wechat-thought-review/scripts/wechat_mirror_extract.py extract \
  --chat "核心群=1234567890@chatroom" \
  --account "大号=张三,我" \
  --account "小号=小张" \
  --start-date "2026-01-01" \
  --output-dir "./my-review-output"

# 5. （v2.0 可选）全模态自检、4.1.9-4.2.x 安全增量补钥与图片/语音/OCR/离线回忆相册导出
python3 skills/wechat-thought-review/scripts/wechat_media_export.py media-doctor
# 如 macOS 微信 4.1.9-4.2.x 缺少 media_0.db 语音库密钥（自动备份原密钥，只增不删）：
python3 skills/wechat-thought-review/scripts/wechat_media_export.py scan-keys-macos --gui-auth
python3 skills/wechat-thought-review/scripts/wechat_media_export.py export-media \
  --chat "核心群=1234567890@chatroom" \
  --start-date "2026-01-01" \
  --output-dir "./my-review-output" \
  --hd-only --newest-first \
  --ocr auto --transcribe auto

# 6. 运行全套单元测试（核心文本 + 全模态解码）
(cd skills/wechat-thought-review && python3 -m unittest discover -s scripts -v)
```

---

## 仓库目录结构

```text
wechat-thought-review/
├── README.md                                          # 项目主页说明
├── LICENSE                                            # MIT 开源协议（仅覆盖本项目自身代码与文档）
├── NOTICE                                             # 第三方工具权属声明与对苍何大佬的致谢
├── CHANGELOG.md                                       # 版本更新记录
├── .gitignore                                         # 自动防误提交聊天记录、密钥与镜像
├── skills/
│   └── wechat-thought-review/                         # 标准 Agent Skill 包
│       ├── SKILL.md                                   # AI Agent 6 阶段执行状态机手册
│       ├── scripts/
│       │   ├── wechat_mirror_extract.py               # 零依赖核心文本提取与定量切片 CLI
│       │   ├── test_wechat_mirror_extract.py          # 核心文本提取单元测试
│       │   ├── wechat_media_export.py                 # v2.0 全模态图片/语音/OCR/相册引擎
│       │   └── test_wechat_media_export.py            # 全模态解码与时间轴单元测试
│       └── references/
│           ├── setup-and-troubleshooting.md           # 安装、macOS TCC 排障与跨平台指南
│           ├── media-export-guide.md                  # v2.0 图片/语音/OCR/离线相册详细手册
│           ├── analysis-prompts.md                    # 5 套反鸡汤提示词与 6 条反 AI 腔红线
│           └── themes-example.json                    # 6 大通用行业/生活主题词典模板
└── examples/
    ├── sample-quant-summary.md                        # 虚拟脱敏定量统计输出示例
    └── sample-report-excerpt.md                       # 虚拟脱敏复盘报告节选示例
```

---

## 隐私、安全与合规边界

- **本地闭环提取与零封号干扰**：数据库镜像同步、清洗和定量计算全部在你本机离线完成，脚本本身不发任何外部网络请求，也不向微信服务器发送任何包或执行自动发消息操作。镜像会占用与原微信数据库相当的磁盘空间，用完后可将 `~/.wechat-thought-review/mirror` 移至废纸篓释放空间。
- **介质与全模态离线处理**：核心纯文本引擎零第三方依赖；v2.0 全模态模块（`.dat`/`wxgf` 解密、SILK 语音解码、本地 `coli`/`whisper` 离线转写、macOS Apple Vision 截图 OCR 与 `timeline.html` 生成）同样 **100% 在本机离线运行**，媒体文件永不自动上传云端。
- **密钥零暴露**：脚本仅检查 `~/.wechat-cli/all_keys.json` 是否存在并以 `0600` 权限复制到隔离目录，绝不在终端或日志打印任何密钥字节、UIN 或 wxid。
- **防误推 Git**：不仅本仓库 `.gitignore` 已屏蔽敏感文件，脚本也会在每次 `--output-dir` 下自动创建或增量补齐 `.gitignore`，忽略 `raw_messages.jsonl`、`slices/`、`images/`、`voices/`、`media_manifest.jsonl`、`slices_multimodal/` 与 `timeline.html`。
- **大模型传输须知**：当你把按月切片交给云端大模型阅读时，切片文本会经由你选择的模型服务商处理。涉及公司商业机密或高度私密的对话，请改用本地大模型，或先由本地脚本批量替换人名与公司名后再分析。
- **合规使用**：本工具仅用于个人整理与复盘**自己本机合法留存的聊天记录**，严禁用于未经授权获取他人数据或任何违反法律法规的用途。

---

## 致谢（Credits）

- **[@canghe_ai/wechat-cli](https://github.com/huohuoer/wechat-cli)**（Apache-2.0 License）：再次郑重感谢原作者 **苍何大佬**！本项目底层微信数据读取完全依托苍何大佬开源的 `wechat-cli`，没有他的出色工作就没有这套复盘流程。请大家多多支持原项目。
- **[zhuobichen/weflow-cli](https://github.com/zhuobichen/weflow-cli)**（MIT License）：郑重感谢作者在 macOS 微信 `4.1.9–4.2.x` 上发现并开源的「32 字节周期 XOR 掩码反推取钥」算法，本仓库 v2.0 的 `scan-keys-macos` 子命令基于该公开思路实现了安全增量补钥与首页 AES 验真。
- 偏好开箱即用桌面图形界面的读者，也可以关注开源项目 **[hicccc77/WeFlow](https://github.com/hicccc77/WeFlow)**。
- 欢迎提 Issue 反馈各平台（macOS / Windows / Linux）与不同 AI 客户端的实测踩坑，一起把普通人上手的摩擦力压到最低。
