# agy-extension

`antigravity-cli` (`agy`) 的跨平台效率增强套件（支持 macOS 与 Windows 10/11），集成了 **二进制自动适配与 YOLO 启动器（`agyud`）** 以及 **多账号角色管理与自动接力调度器（`agyp`）**。

## 目录结构

```text
agy-extension/
├── core/
│   └── patch_agy.py                            # 跨平台二进制解析与修补引擎（macOS ARM64 & Windows x86_64/ARM64）
├── unix/
│   ├── agyud                                   # macOS 启动包装器（mtime 自动适配 + 自动代理探测 + PTY 退出保护 + YOLO 透传）
│   ├── agyp                                    # macOS 多账号 Keychain 快照、PTY 限额自动接力、保活与 `--pty-exec` 守护
│   └── install.sh                              # macOS 一键安装脚本（软链接 agyud / agyp 至 ~/.local/bin）
├── windows/
│   ├── agyud.ps1 / agyud.cmd                   # Windows 启动包装器（UTF-8 编码 + mtime 自动适配 + 自动代理探测 + YOLO 透传）
│   ├── agyp.py / agyp.ps1 / agyp.cmd           # Windows 多账号 DPAPI 快照切换、ConPTY 限额接力、保活与配额查询
│   └── install.ps1                             # Windows 安装脚本（直接从仓库部署脚本，配置 PATH / Profile / AGENTS.md / 定时任务）
├── launchd/
│   └── com.local.agyp-keepalive.plist.example  # macOS 每 3 天定时刷新凭证模板
└── templates/
    └── AGENTS.md                               # 双角色（Planner / Executor）计划接力规范模板
```

---

## 安装

### macOS
```bash
git clone https://github.com/metathrone/agy-extension.git
cd agy-extension
./unix/install.sh
```
脚本会将 `agyud` 与 `agyp` 软链接至 `~/.local/bin`，并自动确保 `~/.local/bin` 已写入 `~/.zshrc` 的 `PATH` 中：
```bash
export PATH="$HOME/.local/bin:$PATH"
```

### Windows 10 / 11 (PowerShell 5.1 / 7)
```powershell
git clone https://github.com/metathrone/agy-extension.git
cd agy-extension
.\windows\install.ps1
```
安装脚本会直接从当前仓库部署 `windows/agyp.py`、`core/patch_agy.py` 至 `%USERPROFILE%\gemini\tools\`，部署 `agyud.ps1` / `agyp.ps1`（自动写入 UTF-8 BOM 以兼容 PowerShell 5.1）与 `agyud.cmd` / `agyp.cmd` 至 `%USERPROFILE%\.local\bin\`，确保用户 `PATH` 与 PowerShell Profile（`agyud` / `agyp` 函数）已配置，更新 `%USERPROFILE%\gemini\AGENTS.md` 接力规范，并注册每日定时保活任务 `AgypKeepalive`。

> - **macOS**：通过软链接挂载仓库目录，后续执行 `git pull` 更新代码后立即生效。
> - **Windows**：部署脚本会复制文件至 `~\gemini\tools` 与 `~\.local\bin`，后续执行 `git pull` 后请重新运行一次 `.\windows\install.ps1` 完成同步。

---

## `agyud` 使用方式（自动适配 + YOLO 模式）

每次运行 `agyud` 时，脚本会通过 `~/.gemini/antigravity-cli/.last_patched_mtime` 进行秒级时间戳比对：未更新时零延迟直接启动；检测到官方客户端更新后自动调用 `core/patch_agy.py --ensure --soft` 完成并发加锁下的原子重签修补，随后携带 `--dangerously-skip-permissions` 透传所有参数启动 `agy`。

### 防掉线、限额监听与新窗口加固能力
- **新开终端自动探测本地代理（双端）**：在启动前，若显式设置了 `AGY_PROXY_URL` 则优先使用；否则若环境尚未设置 `http_proxy` / `https_proxy` / `all_proxy`，会在 `50ms` 内自动探测本机活跃代理端口（依次检查 `127.0.0.1` 的 `7890` / `7897` / `6152` HTTP 混合端口及 `7891` / `1080` / `10808` SOCKS5 端口），自动注入代理并规范 `NO_PROXY=localhost,127.0.0.1,::1`（修复旧配置中 `NO_PROXY=socks5://...` 的写法异常），可通过 `AGY_DISABLE_AUTO_PROXY=1` 关闭。
- **结构化运行日志限额检测（双端）**：`agyp` 在支持 `--log-file` 的 `agy` 版本上会为每个执行会话挂载独立 glog 监听器（优先识别 `E/F` 级真实限额错误，覆盖 5h 限制、企业/模型配额耗尽、`RESOURCE_EXHAUSTED` 与 `HTTP 429`），彻底隔离 `-c` / `-r` / `--conversation` 恢复历史会话时的 TUI 重绘与工具文本误触；可通过 `AGYP_DISABLE_LOG_WATCH=1` 关闭。
- **交互退出防卡死与终端即时还原**：macOS 上直接运行交互式 `agyud` 时会自动委托给无锁、不切换 Keychain 账号快照的 `agyp --pty-exec` 守护运行；Windows 上 `agyp exec` 通过 ConPTY 守护运行（Windows 10 `build < 22000` 对 `Esc` 统一发送原始 `0x1B`，Windows 11+ 发送 `WIN32_ESC_PRESS`）。在 `agy` 执行 `/exit` 或双击/三击 `Ctrl+C` 时：
  - 识别 TUI 退出序列（`\x1b[>4m\x1b[<1u`）并在 `1.2s–1.5s` 优雅收尾窗口后强制终止卡死的后台 Language Server 线程；
  - 即时还原终端模式并输出 `TTY_RESET`（含 `\x1b[<u` 与滚动区复位），避免键盘无响应或底部界面残留。
- **Pre-PTY 升级重签与 `-c` 误切号防护（双端）**：`agyp` 统一在进入原始 PTY / ConPTY 之前先通过 `agyud --patch-only` 完成并发加锁检查与原子替换重签；同时对 `-c` / `--continue` / `-r` / `--resume` / `--conversation` 历史会话重绘自动启用 `8.0s` 限额静默保护窗。
- **上游改版优雅降级 (`--soft`)**：`core/patch_agy.py --ensure --soft` 使用文件锁与原子替换重签；即使未来 `agy` 上游二进制改版导致特征匹配失败，也会打印 `[WARN]` 并继续启动原客户端而非阻断运行。

### 1. 日常启动与参数透传
```bash
# 以全自动权限模式进入交互界面（首次运行或更新后自动完成适配）
agyud

# 透传单次任务指令
agyud "分析当前目录的代码结构"

# 透传原生 CLI 参数（如指定模型或查看帮助）
agyud --help
```

### 2. 跨平台底层适配特性
- **macOS (Apple Silicon / ARM64)**：解析 Mach-O `__TEXT,__text` 段，自动穿透 Homebrew Cask 包装脚本、对 Universal Binary 执行 `lipo -thin arm64` 拆包、执行 `xattr -cr` 清除 `com.apple.quarantine` 隔离属性并完成本地 Ad-hoc `codesign` 重签名。
- **Windows 10/11 (x86_64 & ARM64)**：解析 PE32+ `.text` 段，自动穿透 Scoop `.shim` 与 `.cmd`/`.bat`/`.ps1` 包装脚本、清理 PE Authenticode 签名表/校验和以及 NTFS `Zone.Identifier` 隔离标记。

### 3. 手动维护与回退还原
```bash
# 手动执行二进制适配 / 并发检查 / 降级保护模式
python3 core/patch_agy.py
python3 core/patch_agy.py --ensure --soft

# 从自动生成的 .bak / .universal.bak 备份还原原始二进制文件
python3 core/patch_agy.py --restore
```

### 4. 与 `agyp` 联动
在 macOS 中可将环境变量 `AGY_BIN` 设为 `agyud`（写入 `~/.zshrc`），使 `agyp` 在多账号轮询切号与断点接力时默认以自动适配后的 YOLO 模式启动：
```bash
export AGY_BIN=agyud
```

---

## `agyp` 使用方式

### 一、macOS 版（Keychain 快照 + PTY 自动接力）

#### 1. 保存多账号快照
先用 `agy`（或 `agyud`）登录第一个账号，执行 `agyp save` 将当前 macOS Keychain 中的登录凭证无损导出为本地 `0600` 权限快照（存放在 `~/.gemini/profiles/`）：
```bash
agyp save planner   # 规划专用账号

# 如需新增或替换其他角色账号，先清除当前活动凭证，再重新登录并保存：
agyp logout         # 清除当前活动凭证与角色状态（不影响已有快照）
agyud               # 或 agy，在新会话中完成下一个账号登录
agyp save exec1     # 执行号池 #1
```

#### 2. 日常核心命令
| 命令 | 说明 |
| :--- | :--- |
| `agyp status` | 查看当前激活角色、已识别的 `exec*` 号池及各快照文件更新时间 |
| `agyp save <角色名>` | 将当前 Keychain 中的登录凭证保存为 `<角色名>.b64` 快照 |
| `agyp logout` | 清除 Keychain 中的当前活动凭证并重置 `.current_role`，**不影响任何已保存快照**，便于安全登录新账号后再 `save` |
| `agyp plan [args...]` | 切换至 `planner` 账号前台启动，退出时仅在活动角色仍为 `planner` 时回写刷新后的凭证（防止并发切号或 `logout` 后覆盖其他角色） |
| `agyp exec [args...]` | 切到号池中下一个 `exec*` 账号启动；运行期间若检测到配额受限 / `HTTP 429`，自动优雅结束当前会话、切至下一个执行账号并注入续跑提示 |
| `agyp exec1 [args...]` | 指定 `exec1` 启动，同样具备限额自动切号接力能力 |
| `agyp relay` | 手动切到下一个 `exec*` 账号，并立即注入计划文件断点续跑指令 |
| `agyp keepalive` | 轮询刷新所有已保存快照的凭证（并在结束后切回原激活角色） |
| `agyp usage [角色\|--json]` | 统计账号池下每个账号的 5h / Weekly 剩余配额与刷新时间并汇总均值（别名 `agyp quota`；支持指定单个或多个角色，或加 `--json` 输出结构化结果，结束后自动切回原激活角色） |

#### 3. 配合双角色计划文件断点接力
将 `templates/AGENTS.md` 复制到你的工作区根目录后：
1. 用 `agyp plan` 规划任务并把计划写入 `plans/YYYY-MM-DD-<主题>.md`（每步带 `- [ ]` 勾选框）。
2. 用 `agyp exec` 执行任务；每完成一步勾选 `[x]`，若中途触发限额，`agyp` 会自动切号并引导新账号读取 `git status -s` 与最新计划文件，跳过 `[x]` 直接从第一个 `[ ]` 继续执行。

#### 4. macOS 常用环境变量
| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AGY_BIN` | `agyud` | 底层调用的 CLI 可执行文件名或绝对路径 |
| `AGYP_KEYCHAIN_SERVICE` | `gemini` | macOS Keychain 服务名 |
| `AGYP_KEYCHAIN_ACCOUNT` | `antigravity` | macOS Keychain 账户名 |
| `AGY_PLAN_MODEL` | *(空)* | `agyp plan` 默认附加的 `--model` 参数 |
| `AGY_EXEC_MODEL` | *(空)* | `agyp exec` / `keepalive` 默认附加的 `--model` 参数 |
| `AGYP_RESET_AFTER_SEC` | `1800` | 单账号稳定运行超过该秒数后重置连续切号计数 |
| `AGYP_STARTUP_GRACE_SEC` | 常规 `3.0` / `-c` 会话 `8.0` | 启动后忽略 PTY 文本限额正则匹配的静默保护窗（秒） |
| `AGYP_DISABLE_LOG_WATCH` | `0` | 设为 `1` 关闭独立 `--log-file` glog 限额监听，仅回退 PTY 扫描 |
| `AGY_PROXY_URL` | *(自动探测)* | 显式指定注入的代理地址（优先于环境变量与自动探测，如 `http://127.0.0.1:7890`） |
| `AGY_DISABLE_AUTO_PROXY` | `0` | 设为 `1` 关闭 `agyud` / `agyp` 的本地代理端口自动探测 |
| `AGYUD_SKIP_PTY` | `0` | 设为 `1` 让 `agyud` 不经 `--pty-exec` 守护直接 `exec agy` |

#### 5. 配置 macOS 定时保活（LaunchAgent）
复制 `launchd/com.local.agyp-keepalive.plist.example` 到 `~/Library/LaunchAgents/com.local.agyp-keepalive.plist`，将 `__AGYP_BIN__` 与 `__USER_HOME__` 替换为实际路径后加载：
```bash
launchctl load ~/Library/LaunchAgents/com.local.agyp-keepalive.plist
```
默认每 3 天（`259200` 秒）自动执行一次 `agyp keepalive`，日志输出至 `/tmp/agyp-keepalive.log`。

---

### 二、Windows 版（`windows/agyp.py` + `windows/agyp.ps1`）

Windows 版通过 `windows/agyp.ps1` 调用 `windows/agyp.py`（由 `windows/install.ps1` 部署至 `%USERPROFILE%\gemini\tools\agyp.py`），直接基于 Win32 **凭据管理器（Credential Manager）+ DPAPI 加密**与 **ConPTY 伪终端**实现与 macOS 版完全对等的多账号管理与限额自动接力能力。

#### 1. 保存多账号快照
先用 `agy`（或 `agyud`）登录第一个账号，执行 `agyp save` 将当前 Windows 凭据管理器中的登录条目（默认 `gemini:antigravity`）经 **Windows DPAPI (`crypt32`)** 加密后保存至 `%USERPROFILE%\.gemini\profiles\<角色名>.json`：
```powershell
agyp save planner   # 规划专用账号

# 如需新增或替换其他角色账号，先清除当前活动凭据，再重新登录并保存：
agyp logout         # 清除当前活动凭据与角色状态（不影响已有快照）
agyud               # 或 agy，在新会话中完成下一个账号登录
agyp save exec1     # 执行号池 #1
```

#### 2. 日常核心命令
| 命令 | 说明 |
| :--- | :--- |
| `agyp status` | 查看当前激活角色、凭据目标条目、已识别的 `exec*` 号池及各 `.json` 快照更新时间 |
| `agyp save <角色名>` | 将当前 Windows 凭据管理器中的登录凭据保存为 `<角色名>.json` 快照 |
| `agyp logout` | 清除 Windows 凭据管理器中的当前活动凭据并重置 `.current_role`，**不影响任何已保存快照**，便于安全登录新账号后再 `save` |
| `agyp plan [args...]` | 切换至 `planner` 账号前台启动，退出时仅在活动角色仍为 `planner` 时回写刷新后的凭据（防止并发切号或 `logout` 后覆盖其他角色） |
| `agyp exec [args...]` | 切到号池中下一个 `exec*` 账号启动；通过 **ConPTY + Job Object** 实时监听输出，命中配额受限 / `HTTP 429` 时自动优雅终止当前会话、切至下一个执行账号并注入 `%USERPROFILE%\gemini\plans` 续跑指令 |
| `agyp exec1 [args...]` | 指定 `exec1` 启动，同样具备 ConPTY 限额自动切号接力能力 |
| `agyp relay` | 手动切到下一个 `exec*` 账号，并立即注入计划文件断点续跑指令 |
| `agyp keepalive` | 轮询唤醒并刷新号池内所有已保存 `.json` 快照的 OAuth 凭据，结束后自动切回原激活账号 |
| `agyp usage [角色\|--json]` | 统计账号池下每个账号的 5h / Weekly 剩余配额与刷新时间并汇总均值（别名 `agyp quota`，跳过 `agyud` 补丁检查以加快查询，结束后自动切回原激活角色） |

#### 3. Windows 常用环境变量
| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AGY_BIN` | `agyud` | 底层调用的 CLI 可执行文件或脚本名称 |
| `AGYP_CRED_TARGET` | `gemini:antigravity` | Windows 凭据管理器中的目标条目名 |
| `AGY_PLAN_MODEL` | *(空)* | `agyp plan` 默认附加的 `--model` 参数 |
| `AGY_EXEC_MODEL` | *(空)* | `agyp exec` / `keepalive` 默认附加的 `--model` 参数 |
| `AGYP_RESET_AFTER_SEC` | `1800` | 单账号稳定运行超过该秒数后重置连续切号计数 |
| `AGYP_STARTUP_GRACE_SEC` | 常规 `3.0` / `-c` 会话 `8.0` | 启动后忽略 ConPTY 文本限额正则匹配的静默保护窗（秒） |
| `AGYP_DISABLE_LOG_WATCH` | `0` | 设为 `1` 关闭独立 `--log-file` glog 限额监听，仅回退 ConPTY 扫描 |
| `AGY_PROXY_URL` | *(自动探测)* | 显式指定注入的代理地址（优先于环境变量与自动探测，如 `http://127.0.0.1:7890`） |
| `AGY_DISABLE_AUTO_PROXY` | `0` | 设为 `1` 关闭 `agyud` / `agyp` 的本地代理端口自动探测 |
| `AGYP_PWSH` | 自动探测 `pwsh.exe` | 指定 PowerShell 可执行文件路径 |

#### 4. 配置 Windows 定时保活（任务计划程序）
`.\windows\install.ps1` 会自动注册名为 `AgypKeepalive` 的 Windows 计划任务（每日 10:00 执行 `agyp.ps1 keepalive`，无需管理员权限，兼容 PowerShell 5.1 与 7）。常用运维命令：
```powershell
# 查看定时任务状态与下次运行时间
Get-ScheduledTask -TaskName "AgypKeepalive" | Get-ScheduledTaskInfo

# 立即手动触发一次保活测试
Start-ScheduledTask -TaskName "AgypKeepalive"

# 卸载定时保活任务
Unregister-ScheduledTask -TaskName "AgypKeepalive" -Confirm:$false
```

---

### 三、macOS 版与 Windows 版能力与底层实现对照

两端核心能力**已完全对等**，仅底层系统 API 与快照格式随平台适配：

| 能力项 | macOS (`unix/agyp`) | Windows (`windows/agyp.py`) |
| :--- | :--- | :--- |
| **命令与角色** | `save` / `logout` / `status` / `plan` / `exec` / `relay` / `keepalive` / `usage` (`quota`)<br>`planner` + `exec*` 自然排序号池 | **完全一致** |
| **凭据存储** | Keychain（`security`）<br>`profiles/*.b64`（`0600`），退出按活动角色守卫回写 | Credential Manager（`advapi32`）<br>**DPAPI** 加密 `profiles/*.json`，退出按活动角色守卫回写 |
| **本地代理与热补丁** | 自动探测本机活跃代理端口并修正 `NO_PROXY`<br>进入 PTY 前预检并自动修补升级后的 `agy` | 自动探测本机活跃代理端口并修正 `NO_PROXY`<br>进入 ConPTY 前 `--patch-only` 预检并自动修补升级后的 `agy` |
| **限额自动接力** | POSIX `pty` + `--log-file` glog 监听<br>优雅退出、自动切号并注入 `-i` 续跑指令 | **ConPTY + Job Object** + `--log-file` glog 监听<br>优雅退出、自动切号并注入 `-i` 续跑指令 |
| **终端保护** | Kitty / Warp 原始字节透传<br>双击 `Ctrl+C` 兜底 + `TTY_RESET` | VT 模式透传 + UTF-8 代码页保护<br>Win10 原始 `0x1B` / Win11+ `WIN32_ESC_PRESS` + 双击 `Ctrl+C` + `TTY_RESET` |
| **并发锁** | `fcntl.flock` | `msvcrt.locking` |
| **环境变量** | `AGY_BIN` / `AGY_PLAN_MODEL` / `AGY_EXEC_MODEL`<br>`AGYP_RESET_AFTER_SEC` / `AGYP_DISABLE_LOG_WATCH` | 同左 + `AGYP_CRED_TARGET` / `AGYP_PWSH` |
| **定时保活** | `launchd`（`com.local.agyp-keepalive.plist`） | 任务计划程序（`AgypKeepalive`） |

---

## 安全提醒
- 本地账号快照（macOS：`~/.gemini/profiles/*.b64`；Windows：`%USERPROFILE%\.gemini\profiles\*.json`）包含敏感登录凭证，**切勿提交到任何 Git 仓库**。
- 避免同时在多个终端并发运行 `agyp` 切号（两端均内置并发文件锁告警：macOS `fcntl.flock` / Windows `msvcrt.locking`）。
