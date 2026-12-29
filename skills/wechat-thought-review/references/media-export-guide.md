# 全模态媒体导出指南（图片 / 语音条 / 本地 OCR / 离线回忆相册）

本指南对应脚本 `scripts/wechat_media_export.py`（v2.0 新增），用于在不破坏核心文本脚本「纯 Python 标准库零依赖」的前提下，为需要**保存聊天图片、导出语音条、离线语音转文字、本地截图 OCR、以及生成可点击播放的离线回忆相册（`timeline.html`）**的场景提供一站式能力。

> **隐私铁律**：所有数据库解密、`.dat` 解密、`wxgf` 高清解码、SILK 音频转换、离线 ASR、Apple Vision OCR 与 `timeline.html` 渲染均 **100% 在本机离线完成**，绝不向任何外部服务器上传媒体文件或密钥。

---

## 一、v2.0 攻克的 4 个核心痛点

多数开源微信导出脚本在微信 4.x（macOS / Windows）上会卡在四个地方，本模块全部给出了确定性解法：

1. **零内存扫描解 V2 图片（`.dat` `070856320807`）**：
   - 无需挂载调试器或二次扫描内存，直接读取微信本地 `app_data/net/kvcomm` 下的 `key_<uin>_*.statistic` 或新版 `monitordata_<uin>_*` 文件名，自动推导 `(md5(uin + wxid)[:16], uin & 0xFF)` 候选密钥；同时兼容旧版单字节 XOR 与 V1 `.dat`。
2. **原生解码高清 `wxgf`（突破缩略图限制）**：
   - 微信 4.x 大量高清原图解密后是腾讯私有 `wxgf` 封装（实为长度前缀 HEVC 帧）。脚本自动定位 VPS (`0x40 0x01`) 提取 Annex-B 码流并调用本地 `ffmpeg` 还原高清 JPEG/PNG，解码失败时自动回退至同图 `_t.dat` 缩略图，保证不丢图。
3. **`hardlink.db` 一对一精准映射**：
   - 微信 4.x 消息 XML 中的 `md5` 与磁盘 `msg/attach/<chat_md5>/Img/YYYY-MM/*.dat` 文件名并不直接一致。脚本自动解密镜像中的 `hardlink/hardlink.db`，通过 `image_hardlink_info_v4 (md5 -> file_name)` 精准绑定每一条消息与其对应的真实图片，同时保留 `packed_info_data` 与时间窗兜底。
4. **语音条导出 + 本地离线 ASR + 零成本苹果 GPU OCR + 离线时间轴相册**：
   - 解密 `message/media_0.db`（含 `-wal` 合并），按 `Msg.server_id == VoiceInfo.svr_id` 提取 SILK v3 音频并转换为通用 `.mp3`；
   - 可选调用本地离线语音识别（`coli asr` SenseVoice 或 `whisper`）生成 `[语音 Xs 转写]`，与 macOS 原生 `Vision.framework` GPU 截图 OCR（`[图片OCR]`）一起合并回按月切片 `slices_multimodal/month_YYYY-MM.txt`，让大模型第一次真正「听见语音里的情绪、读懂截图里的干货」；
   - 同步生成单页无依赖的离线记忆时间轴 `timeline.html`（支持音频直接点击播放、大图弹窗灯箱、按月跳转、按类型过滤、以及文字/语音转写/图片 OCR 全文实时搜索）。

---

## 二、前置环境一键自检（`media-doctor`）

```bash
python3 "<SKILL_DIR>/scripts/wechat_media_export.py" media-doctor
```

根据输出 JSON 按需补齐依赖（纯文本复盘用户无需安装以下任何包）：

| 能力 | 所需依赖 | 安装方式 |
|---|---|---|
| 解密微信 4.x 库与 V1/V2 图片 | `pycryptodome` + `zstandard` | `pip install pycryptodome zstandard` |
| 高清 `wxgf` 解码 & 语音转 MP3 | `ffmpeg` | macOS: `brew install ffmpeg` / Win: `winget install Gyan.FFmpeg` |
| 语音 SILK v3 转 MP3 播放 | `pilk`（或 `silk-python`） | `pip install pilk`（不装也能导出原始 `.silk`） |
| 本地离线语音转文字（可选） | `coli` (SenseVoice) 或 `openai-whisper` | 任选其一，或传 `--transcribe none` 跳过 |
| 本地截图中文/英文 OCR（可选） | macOS 原生 `Vision.framework` | macOS 开箱即用（零 pip 依赖）；其他系统传 `--ocr none` |

---

## 三、语音条专项排障与微信 `4.1.9–4.2.x` 增量补钥

语音条原始音频存储在 `message/media_0.db` 中，能否导出取决于 `~/.wechat-cli/all_keys.json` 里是否包含 `message/media_0.db` 的密钥：

- **情况 A：macOS 微信 `4.1.9–4.2.x`（推荐内置 `scan-keys-macos` 一键安全增量补钥）**：
  - 微信 4.1.9+ 将内存里的 `x'<64hex key><32hex salt>'` 改成了 **32 字节周期 XOR 掩码保护**，上游 `wechat-cli 0.2.4` 扫明文会返回 `0 个密钥`——**切勿直接运行 `sudo wechat-cli init --force`，否则会清空原有密钥！**
  - 本工具内置了基于 `zhuobichen/weflow-cli`（MIT License）公开思路的安全增量扫描命令，直接用文件头 16 字节 `salt` 反推 32 字节掩码并用首页 AES-256-CBC 验真，自动先备份原 `all_keys.json` 再只增不删合入：
    ```bash
    # 前提：桌面微信处于已登录状态，且已在任意聊天点播过 1 条语音（确保 media_0.db 在内存中）
    # 重要防坑：如 macOS 开启了 SIP 需要补签 com.apple.security.get-task-allow，
    # 请务必用 APFS 零空间副本操作（cp -cR /Applications/WeChat.app /tmp/WeChat-Debug.app），
    # 切勿原地重签正式版 /Applications/WeChat.app，否则会导致 macOS 录屏截图与自动登录权限失效！
    # 取完密钥后直接删除临时副本，日常继续使用原厂签名的正式版微信。
    python3 "<SKILL_DIR>/scripts/wechat_media_export.py" scan-keys-macos --gui-auth
    ```
  - 跑完重跑 `media-doctor`，看到 `"media_voice_db_key_present": true` 即可完整导出全部语音并离线转文字。
- **情况 B：桌面微信版本 `<= 4.1.8.100`**：
  - 务必**先备份已有密钥**：`cp -p ~/.wechat-cli/all_keys.json ~/.wechat-cli/all_keys.json.bak`；
  - 在电脑桌面微信里点播 1 条语音条，然后运行 `sudo wechat-cli init --force`（Windows 在管理员终端运行 `wechat-cli init --force`）；若意外返回 0 个密钥，立刻还原 `.bak`。
- **只导高清图、暂不导语音**：任意版本只要已有 `message_0.db` 与 `hardlink.db` 密钥，直接加 `--no-voices --hd-only` 即可稳定导出高清图片（V2/`wxgf`）、Revision3 长截图分块 OCR 与离线相册 `timeline.html`。

---

## 四、标准导出命令

### 1. 与纯文本复盘无缝合流（推荐）

先按主流程 `SKILL.md` Phase 3 跑完 `wechat_mirror_extract.py extract --output-dir "./wechat-review-output"`，再向**同一个输出目录**追加运行媒体导出：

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

> 若只导出本人在群聊里发的图片和语音，加上与 `extract` 相同的 `--account "大号=你的昵称,我"`；若是情侣/夫妻/家人/同事关系复盘，省略 `--account` 即可保留双方全部图片与语音。

### 2. 只导图片 + 本地 OCR（暂未抓到语音库密钥时）

```bash
python3 "<SKILL_DIR>/scripts/wechat_media_export.py" export-media \
  --chat "对话对象=<chat_username>" \
  --start-date "2026-01-01" \
  --output-dir "./wechat-review-output" \
  --no-voices \
  --ocr vision
```

### 3. 导出目录产物说明

运行完毕后，`<output-dir>` 下会新增以下全部受 `.gitignore` 自动保护的本地文件：

- `images/`：按 `YYYYMMDD_HHMMSS_发言人_hash.jpg/.png` 命名的解密高清图片；
- `voices/`：按 `YYYYMMDD_HHMMSS_发言人_时长s_svrid.mp3`（无 `pilk` 时为 `.silk`）命名的语音条；
- `media_manifest.jsonl`：每条媒体对应的精确时间戳、发言人、解码模式、本地相对路径、OCR 文字或语音转写；
- `slices_multimodal/month_YYYY-MM.txt`：把文字记录 + `[语音 Xs 转写]` + `[图片OCR]` 按时间线无缝拼接后的全模态复盘切片，直接喂给 Phase 4 阅读器即可把语音和截图内容纳入年度复盘；
- `timeline.html`：用浏览器直接双击打开的离线记忆相册，支持点击播放语音、大图弹窗、月份跳转、类型过滤和 OCR/转写实时搜索。

---

## 五、常见问题与安全提醒

1. **为什么早期月份（或部分未点开过的图片）只导出了缩略图，且跳过 OCR？**
   - 桌面版微信默认仅拉取约 180–220px 的 `_t.dat` 缩略图，且会自动清理约 45–60 天前的大图缓存；只有你在电脑微信中点开查看大图、或开启了「微信设置 -> 通用 -> 自动下载小于 20MB 的文件」后收到的图片，才会在本地保留高清 `.dat` / `_h.dat`。
   - 对 200px 缩略图强跑 OCR 会产生大量糊字乱码并污染复盘语料。脚本默认启用**清晰度门禁**：仅对高清原图（非缩略图且满足 `--ocr-min-px 360`）运行 Apple Vision Revision3 OCR（并自动对长截图纵向分块防字小变糊、按 `--ocr-min-conf 0.55` 过滤低置信度噪点），低清缩略图保留供浏览但自动跳过 OCR。
   - 如只想导出清晰大图，可加 `--hd-only`；如只想抽样看近期最新高清图与语音，加 `--newest-first`；若需把旧图补齐成高清，只需在电脑微信的「聊天记录 -> 图片与视频」里点开对应月份的图片触发缓存，再重跑 `export-media` 即可。
2. **截图很多时 OCR 会不会很慢？**
   - 脚本将单次运行的全部高清图片打包送入一次 macOS Swift `VNRecognizeTextRequestRevision3` 批处理进程，实测每张高清图仅需约 0.3–0.6 秒（由 Apple Silicon Neural Engine/GPU 加速）。若图量超过千张，可配合 `--hd-only --newest-first --max-images 300` 分批处理，或传 `--ocr none` 只建相册不做 OCR。
3. **离线回忆相册能直接发给别人看吗？**
   - `timeline.html` 通过相对路径引用同目录下的 `images/` 和 `voices/`。如需分享给伴侣或家人留作纪念，把整个 `<output-dir>` 里的 `timeline.html`、`images/`、`voices/` 一起打包离线发送即可；注意**切勿提交到公开 Git 仓库**。
