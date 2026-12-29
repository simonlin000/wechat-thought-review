# 环境配置与高频故障排障指南

本手册供 AI Agent 在执行 Phase 1–2 遇到卡点时速查，也供用户手动排障参考。

---

## 1. 基础环境安装

### 前置依赖
- **Python 3.10+**（仅使用标准库，无需安装任何第三方 pip 包）
- **Node.js 14+** 与 `npm`
- **桌面版微信**（已在本机登录，且本机留存有需要复盘的历史记录）

### 安装 `wechat-cli`

> 权属声明与致谢：`@canghe_ai/wechat-cli` **并非本项目开发**，而是由原作者 **苍何大佬** 开源的独立项目（仓库：https://github.com/huohuoer/wechat-cli ，Apache-2.0 协议）。感谢苍何大佬的开源贡献，本项目仅在其基础上提供只读镜像封装与上层复盘工作流。
>
> 常见误记：很多人会把它记成 `wxcli`，实际 npm 包名为 `@canghe_ai/wechat-cli`，安装后的命令名是 `wechat-cli`。

```bash
# macOS Apple Silicon (arm64) 推荐 npm 全局安装
npm install -g @canghe_ai/wechat-cli

# Windows / Linux / Intel Mac 推荐 pip 安装（要求 Python >= 3.10）
pip install wechat-cli

wechat-cli --version
```

安装完成后，确保桌面版微信处于打开并登录状态，执行初始化以提取本机数据库解密密钥（macOS / Linux 通常需要 `sudo wechat-cli init`，具体系统与微信版本要求如 `WeChat <= 4.1.8.100` 请以原仓库 `huohuoer/wechat-cli` 最新 README 为准）：

```bash
# macOS / Linux
sudo wechat-cli init

# Windows
wechat-cli init
```

正常成功后会在 `~/.wechat-cli/` 生成两个文件：
- `config.json`（记录微信加密数据库目录 `db_dir`）
- `all_keys.json`（本机数据库解密密钥——**绝对不要打开打印、截图或上传给任何人**）

---

## 2. 高频头号坑：macOS `Operation not permitted`（TCC 权限拦截）

### 症状
执行 `doctor` 或 `sync` 时出现：
- `PermissionError: [Errno 1] Operation not permitted`
- 路径通常位于 `~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/.../db_storage`

### 根因
macOS 的 TCC（Transparency, Consent, and Control）沙盒机制保护微信容器目录。**即使使用 `sudo` 或 `root` 权限也无法绕过**，必须由系统层面把「完全磁盘访问权限（Full Disk Access）」授予当前发起读取的宿主应用程序。

### 解决步骤
1. 让脚本自动弹出对应设置页面：
   ```bash
   python3 scripts/wechat_mirror_extract.py doctor --open-fda
   ```
   （等价于手动打开：**系统设置 -> 隐私与安全性 -> 完全磁盘访问权限**）
2. 找到并开启**实际运行命令的宿主应用**：
   - 在桌面端 AI 应用中运行（如 Antigravity、Cursor、VS Code、Windsurf）：勾选对应的桌面应用；
   - 在终端中运行（如 Claude Code、Codex CLI）：勾选你用的终端（Terminal / iTerm2 / Warp / Ghostty）。
3. 勾选后系统通常会提示「退出并重新打开」该应用，点击重启后权限立即生效。
4. 重新运行 `doctor`，看到 `"ready_to_sync": true` 即通过。

---

## 3. 为什么一定要用「只读镜像同步」？

桌面版微信在运行期间持续读写本地 SQLite WAL 文件。如果直接让 `wechat-cli` 指向原 `db_storage`：
- 容易触发数据库锁竞争（`database is locked`）或读到半截事务；
- 极端情况下会干扰微信自身写入。

本 Skill 的 `sync` 命令遵循严格隔离策略：
1. 以只读方式通过 `rsync -a --delete`（macOS/Linux）或 `robocopy /MIR`（Windows）把 `db_storage` 复制到 `~/.wechat-thought-review/mirror/db_mirror`；
2. 在 `~/.wechat-thought-review/mirror/home/.wechat-cli/` 生成独立 `config.json` 指向镜像目录，并以 `0600` 权限复制 `all_keys.json`；
3. 所有 `discover` / `extract` 命令强制设置隔离 `HOME` 与 `--config`，全程不触碰活微信目录。

### 如何同步刚发的新消息与释放磁盘空间？
默认 30 分钟内会复用已有镜像；如果刚在微信聊完天想马上同步最新数据，传 `--force`（或 `extract --force-sync`）：

```bash
python3 scripts/wechat_mirror_extract.py sync --force
```

注意：只读镜像会复制一份与原微信 `db_storage` 体积相当的副本（通常为数百 MB 至数 GB）。全程仅离线读取本机副本，不向微信服务器发请求；复盘结束后若不再需要，可直接将 `~/.wechat-thought-review/mirror` 移至废纸篓释放空间。核心文本提取脚本 `wechat_mirror_extract.py` 默认专注文字消息；如需同时导出图片、语音条、离线转写、截图 OCR 与离线回忆相册，请参阅 `references/media-export-guide.md`。

---

## 4. `wechat-cli init` 常见问题

| 现象 | 排查与解决 |
|---|---|
| 提示找不到微信进程 | 先打开桌面版微信并完成扫码登录，不要只停在扫码页。 |
| macOS 提示权限不足或无法读取内存 | macOS 4.x 新架构或开启 SIP 的机器上，请查阅 `@canghe_ai/wechat-cli` 官方仓库最新 README 的对应微信版本说明；必要时确认微信版本在支持范围内。 |
| 微信更新大版本后突然解密失败 | 微信大版本升级可能轮换密钥或变更目录结构，重新执行 `wechat-cli init --force` 后再跑 `sync --force`。 |
| 找不到历史月份（比如只从今年 7 月开始） | 换过新电脑或重装过微信的机器，本地数据库只包含**首次在这台电脑登录之后**同步下来的消息。若需要更早的记录，先用手机微信的「聊天记录迁移与备份 -> 迁移到电脑」把旧记录迁入本机，再重新 `sync --force`。 |

---

## 5. Windows 与 Linux 注意事项

- **Windows**：
  - 推荐使用 `pip install wechat-cli`（要求 Python >= 3.10；原仓库 npm 包当前默认仅提供 macOS arm64 预编译二进制）；
  - `sync` 会优先调用系统自带的 `robocopy /MIR`（不可用时自动退回 Python `shutil.copytree`）；
  - 若 PowerShell 中文编码异常，先执行 `chcp 65001` 并设置 `$env:PYTHONUTF8=1`。
- **Linux**：
  - 推荐使用 `pip install wechat-cli`（要求 Python >= 3.10）；
  - 若使用 Flatpak/Wine 运行微信，可在 `wechat-cli init --db-dir <路径>` 手动指定数据库路径。

---

## 6. 无法运行 `wechat-cli` 时的零摩擦替代方案

如果你的系统环境暂时无法通过 `wechat-cli init` 提取密钥，依然可以完整复用本 Skill 的定量统计、按月切片和思想演变分析能力：
1. 使用任意合法合规的本地导出方式，将目标群聊天记录导出为 `.txt`、`.csv` 或 `.jsonl`：
   - `.txt` 支持 `[YYYY-MM-DD HH:MM] 发言人: 内容` 或 `YYYY-MM-DD HH:MM:SS 发言人`（换行接内容）；
   - `.csv` 支持常见列名（`timestamp`/`time`/`StrTime`、`sender`/`NickName`、`text`/`content`/`StrContent`）。
2. 运行本脚本的 `parse-txt` 子命令：
   ```bash
   python3 scripts/wechat_mirror_extract.py parse-txt \
     --input "目标群=/path/to/chat.txt" \
     --account "大号=我的昵称" \
     --output-dir "./wechat-review-output"
   ```
3. 随后正常进入 Phase 4 和 Phase 5，使用 `references/analysis-prompts.md` 完成复盘。
