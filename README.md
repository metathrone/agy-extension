# agy-extension

面向 macOS 的 **Antigravity CLI (`agy`) 多账号角色管理与自动接力扩展工具（`agyp`）**。

## 核心特性
- **多账号 Keychain 无损快照**：将已登录的多个账号分别保存为 `planner`、`exec1`、`exec2`... 本地 `0600` 权限快照，切换角色时自动读写 macOS Keychain 并在会话结束后回写最新刷新后的凭证。
- **PTY 透传与限额自动接力**：完整保留终端原始按键序列（含 Kitty 键盘协议 / Warp / 窗口自适应 `SIGWINCH`），当执行角色遇到配额受限 / `HTTP 429` 时自动切换至号池内下一个 `exec*` 账号并注入计划文件续跑指令。
- **并发锁保护**：使用 `flock` 防止多终端同时切号导致 Keychain 凭证互相覆盖。
- **定时保活（LaunchAgent）**：内置 macOS `launchd` 模板，每 3 天自动轮询刷新所有快照凭证，避免长期未登录过期。

## 环境要求
- macOS（依赖系统 `security` Keychain 工具）
- Python 3.10+（无任何第三方依赖，纯标准库实现）
- 已安装 `agy`（Antigravity CLI）

## 安装

```bash
git clone https://github.com/metathrone/agy-extension.git
cd agy-extension

# 仅安装 agyp 到 ~/.local/bin/agyp
./install.sh

# 同时安装并加载 macOS 定时保活 LaunchAgent
./install.sh --with-keepalive
```

确保 `~/.local/bin` 已加入 `~/.zshrc` 的 `PATH`：
```bash
export PATH="$HOME/.local/bin:$PATH"
```

## 使用方法

### 1. 保存账号快照
先用 `agy` 登录第一个账号，然后保存快照：
```bash
agyp save planner   # 规划专用账号
# 退出并登录下一个账号后：
agyp save exec1     # 执行号池 #1
agyp save exec2     # 执行号池 #2
```

### 2. 日常命令
```bash
agyp status         # 查看当前激活角色与号池快照状态
agyp plan           # 切换至 planner 启动 agy
agyp exec           # 切换至下一个 exec 账号启动，遇限额自动切号接力
agyp exec1          # 指定 exec1 启动，遇限额自动切号接力
agyp relay          # 切换至下一个 exec 账号并立即注入计划文件续跑指令
agyp keepalive      # 手动轮询刷新所有快照凭证
```

## 环境变量配置（全通用可定制）

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AGY_BIN` | `agy` | 底层调用的 CLI 可执行文件名或绝对路径 |
| `AGYP_PROFILE_DIR` | `~/.gemini/profiles` | 账号快照与锁文件存放目录（权限 `0700`） |
| `AGYP_PLANS_DIR` | `~/plans` | 断点接力时读取计划文件的目录 |
| `AGYP_RELAY_PROMPT` | 内置中文续跑提示词 | 自动接力或 `agyp relay` 时注入的续跑提示 |
| `AGY_PLAN_MODEL` | *(空)* | `agyp plan` 默认附加的 `--model` 参数 |
| `AGY_EXEC_MODEL` | *(空)* | `agyp exec` / `keepalive` 默认附加的 `--model` 参数 |
| `AGYP_RESET_AFTER_SEC` | `1800` | 单账号稳定运行超过该秒数后重置连续切号计数 |

## 安全说明
- 所有 `.b64` 快照文件仅保存在本机 `~/.gemini/profiles`（目录权限 `0700`，文件权限 `0600`），**切勿将 `~/.gemini/profiles` 提交到任何 Git 仓库**。
