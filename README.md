# agy-extension

`antigravity-cli` (`agy`) 的跨平台效率增强套件（支持 macOS 与 Windows 10/11），集成了 **二进制自动适配与 YOLO 启动器（`agyud`）** 以及 **多账号角色管理与自动接力调度器（`agyp`）**。

## 目录结构

```text
agy-extension/
├── core/
│   └── patch_agy.py                            # 跨平台二进制解析与修补引擎（macOS ARM64 & Windows x86_64/ARM64）
├── unix/
│   ├── agyud                                   # macOS 启动包装器（mtime 自动适配 + YOLO 参数透传）
│   ├── agyp                                    # macOS 多账号 Keychain 快照、PTY 限额自动接力与保活
│   └── install.sh                              # macOS 一键安装脚本（软链接 agyud / agyp 至 ~/.local/bin）
├── windows/
│   ├── agyud.ps1 / agyud.cmd                   # Windows 启动包装器（UTF-8 编码 + mtime 自动适配 + YOLO 透传）
│   ├── agyp.ps1 / agyp.cmd                     # Windows 多账号快照切换、自动故障转移与保活
│   └── install.ps1                             # Windows 一键安装脚本（生成 .cmd、写入 Profile 并注册定时保活任务）
├── launchd/
│   └── com.local.agyp-keepalive.plist.example  # macOS 每 3 天定时刷新凭证模板
└── templates/
    └── AGENTS.md                               # 双角色（Planner / Executor）计划接力规范模板
```

---

## 安装

### macOS
```bash
git clone [https://github.com/metathrone/agy-extension.git](https://github.com/metathrone/agy-extension.git)
cd agy-extension
./unix/install.sh
```
脚本会将 `agyud` 与 `agyp` 软链接至 `~/.local/bin`，并自动确保 `~/.local/bin` 已写入 `~/.zshrc` 的 `PATH` 中：
```bash
export PATH="$HOME/.local/bin:$PATH"
```

### Windows 10 / 11 (PowerShell)
```powershell
git clone [https://github.com/metathrone/agy-extension.git](https://github.com/metathrone/agy-extension.git)
cd agy-extension
.\windows\install.ps1
```
安装脚本会自动在 `%USERPROFILE%\.local\bin` 生成 `agyud.cmd` 与 `agyp.cmd`，将 `agyud` / `agyp` 函数写入 PowerShell Profile（避免 Windows Terminal 中按 `Ctrl+C` 触发批处理终止确认提示），并注册后台定时保活任务。

> 两端均通过软链接或 Profile 函数挂载仓库目录，后续执行 `git pull` 更新代码后无需重新运行安装脚本即可直接生效。

---

## `agyud` 使用方式（自动适配 + YOLO 模式）

每次运行 `agyud` 时，脚本会通过 `~/.gemini/antigravity-cli/.last_patched_mtime` 进行秒级时间戳比对：未更新时零延迟直接启动；检测到官方客户端更新后自动调用 `core/patch_agy.py` 完成二进制修补，随后携带 `--dangerously-skip-permissions` 无损透传所有参数启动 `agy`。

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
# 手动执行二进制适配
python3 core/patch_agy.py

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
先用 `agy` 登录第一个账号，执行 `agyp save` 将当前 macOS Keychain 中的登录凭证无损导出为本地 `0600` 权限快照（存放在 `~/.gemini/profiles/`）：
```bash
agyp save planner   # 规划专用账号
# 退出并登录下一个账号后：
agyp save exec1     # 执行号池 #1
agyp save exec2     # 执行号池 #2
```

#### 2. 日常核心命令
| 命令 | 说明 |
| :--- | :--- |
| `agyp status` | 查看当前激活角色、已识别的 `exec*` 号池及各快照文件更新时间 |
| `agyp plan [args...]` | 切换至 `planner` 账号前台启动，退出时自动回写刷新后的凭证 |
| `agyp exec [args...]` | 切到号池中下一个 `exec*` 账号启动；运行期间若检测到配额受限 / `HTTP 429`，自动优雅结束当前会话、切至下一个执行账号并注入续跑提示 |
| `agyp exec1 [args...]` | 指定 `exec1` 启动，同样具备限额自动切号接力能力 |
| `agyp relay` | 手动切到下一个 `exec*` 账号，并立即注入计划文件断点续跑指令 |
| `agyp keepalive` | 轮询刷新所有已保存快照的凭证（并在结束后切回原激活角色） |

#### 3. 配合双角色计划文件断点接力
将 `templates/AGENTS.md` 复制到你的工作区根目录后：
1. 用 `agyp plan` 规划任务并把计划写入 `plans/YYYY-MM-DD-<主题>.md`（每步带 `- [ ]` 勾选框）。
2. 用 `agyp exec` 执行任务；每完成一步勾选 `[x]`，若中途触发限额，`agyp` 会自动切号并引导新账号读取 `git status -s` 与最新计划文件，跳过 `[x]` 直接从第一个 `[ ]` 继续执行。

#### 4. macOS 常用环境变量
| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AGY_BIN` | `agy` / `agyud` | 底层调用的 CLI 可执行文件名或绝对路径 |
| `AGYP_PROFILE_DIR` | `~/.gemini/profiles` | 账号快照与锁文件目录（`0700`） |
| `AGYP_PLANS_DIR` | `~/plans`（或 `~/gemini/plans`） | 自动接力读取计划文件的目录 |
| `AGYP_RELAY_PROMPT` | 内置中文续跑指令 | 切号接力时自动注入的提示词 |
| `AGY_PLAN_MODEL` | *(空)* | `agyp plan` 默认附加的 `--model` 参数 |
| `AGY_EXEC_MODEL` | *(空)* | `agyp exec` / `keepalive` 默认附加的 `--model` 参数 |
| `AGYP_RESET_AFTER_SEC` | `1800` | 单账号稳定运行超过该秒数后重置连续切号计数 |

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
先用 `agy` 登录第一个账号，执行 `agyp save` 将当前 Windows 凭据管理器中的登录条目（默认 `gemini:antigravity`）经 **Windows DPAPI (`crypt32`)** 加密后保存至 `%USERPROFILE%\.gemini\profiles\<角色名>.json`：
```powershell
agyp save planner   # 规划专用账号
# 退出并登录下一个账号后：
agyp save exec1     # 执行号池 #1
agyp save exec2     # 执行号池 #2
```

#### 2. 日常核心命令
| 命令 | 说明 |
| :--- | :--- |
| `agyp status` | 查看当前激活角色、凭据目标条目、已识别的 `exec*` 号池及各 `.json` 快照更新时间 |
| `agyp plan [args...]` | 切换至 `planner` 账号前台启动，退出时自动将刷新后的凭据回写到 DPAPI 快照 |
| `agyp exec [args...]` | 切到号池中下一个 `exec*` 账号启动；通过 **ConPTY + Job Object** 实时监听输出，命中配额受限 / `HTTP 429` 时自动优雅终止当前会话、切至下一个执行账号并注入 `%USERPROFILE%\gemini\plans` 续跑指令 |
| `agyp exec1 [args...]` | 指定 `exec1` 启动，同样具备 ConPTY 限额自动切号接力能力 |
| `agyp relay` | 手动切到下一个 `exec*` 账号，并立即注入计划文件断点续跑指令 |
| `agyp keepalive` | 轮询唤醒并刷新号池内所有已保存 `.json` 快照的 OAuth 凭据，结束后自动切回原激活账号 |

#### 3. Windows 常用环境变量
| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `AGY_BIN` | `agyud` | 底层调用的 CLI 可执行文件或脚本名称 |
| `AGYP_CRED_TARGET` | `gemini:antigravity` | Windows 凭据管理器中的目标条目名 |
| `AGY_PLAN_MODEL` | *(空)* | `agyp plan` 默认附加的 `--model` 参数 |
| `AGY_EXEC_MODEL` | *(空)* | `agyp exec` / `keepalive` 默认附加的 `--model` 参数 |
| `AGYP_RESET_AFTER_SEC` | `1800` | 单账号稳定运行超过该秒数后重置连续切号计数 |
| `AGYP_PWSH` | 自动探测 `pwsh.exe` | 指定 PowerShell 可执行文件路径 |

#### 4. 配置 Windows 定时保活（任务计划程序）
`.\windows\install.ps1` 会在末尾自动注册名为 `agyp-keepalive` 的 Windows 计划任务（无需管理员权限）。如需手动注册或调整周期，可在 PowerShell 中执行：
```powershell
$ScriptPath = "$HOME\.local\bin\agyp.cmd"
$Action     = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$ScriptPath`" keepalive >> `"$HOME\.gemini\agyp-keepalive.log`" 2>&1"
$Trigger    = New-ScheduledTaskTrigger -Daily -DaysInterval 3 -At "10:00AM"
$Settings   = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName "agyp-keepalive" -Action $Action -Trigger $Trigger -Settings $Settings -Force
```

常用运维命令（日常日志输出至 `%USERPROFILE%\.gemini\agyp-keepalive.log`）：
```powershell
# 查看定时任务状态与下次运行时间
Get-ScheduledTask -TaskName "agyp-keepalive" | Get-ScheduledTaskInfo

# 立即手动触发一次保活测试
Start-ScheduledTask -TaskName "agyp-keepalive"

# 卸载定时保活任务
Unregister-ScheduledTask -TaskName "agyp-keepalive" -Confirm:$false
```

---

### 三、macOS 版与 Windows 版能力与底层实现对照

两端核心能力**已完全对等**，仅底层系统 API 与快照格式随平台适配：

| 能力项 | macOS 版 (`unix/agyp`) | Windows 版 (`windows/agyp.py` + `agyp.ps1`) |
| :--- | :--- | :--- |
| **命令集与双角色模型** | `save` / `status` / `plan` / `exec` / `execN` / `relay` / `keepalive`（`planner` + `exec*` 自然排序号池） | **完全一致**（`save` / `status` / `plan` / `exec` / `execN` / `relay` / `keepalive`） |
| **凭据存储与回写** | macOS Keychain（`security` CLI），Base64 快照存 `~/.gemini/profiles/*.b64`（`0600`），退出自动回写 | Windows Credential Manager（`advapi32`），**DPAPI 加密**存 `%USERPROFILE%\.gemini\profiles\*.json`，退出自动回写 |
| **限额检测与自动接力** | POSIX `pty` 实时流监听 `429`/配额耗尽，优雅终止并自动切号注入 `plans/` 续跑指令 | Windows **ConPTY + Job Object** 实时流监听，优雅终止并自动切号注入 `plans/` 续跑指令 |
| **终端复位与中断保护** | 原始字节直通、Kitty/Warp 兼容、双击 `Ctrl+C` 兜底 + `TTY_RESET` | VT 模式透传、UTF-8 代码页保护、双击 `Ctrl+C` 兜底 + `TTY_RESET` |
| **并发锁保护** | `fcntl.flock`（`~/.gemini/profiles/.agyp.lock`） | `msvcrt.locking`（`%USERPROFILE%\.gemini\profiles\.agyp.lock`） |
| **环境变量支持** | `AGY_BIN`、`AGY_PLAN_MODEL`、`AGY_EXEC_MODEL`、`AGYP_RESET_AFTER_SEC` | 同左 + `AGYP_CRED_TARGET`（默认 `gemini:antigravity`）、`AGYP_PWSH` |
| **定时保活机制** | `launchd`（`com.local.agyp-keepalive.plist`） | Windows 任务计划程序（`agyp-keepalive`，由 `install.ps1` 自动注册） |

---

## 安全提醒
- 本地账号快照（macOS：`~/.gemini/profiles/*.b64`；Windows：`%USERPROFILE%\.gemini\profiles\*.json`）包含敏感登录凭证，**切勿提交到任何 Git 仓库**。
- 避免同时在多个终端并发运行 `agyp` 切号（两端均内置并发文件锁告警：macOS `fcntl.flock` / Windows `msvcrt.locking`）。
