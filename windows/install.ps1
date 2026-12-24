$ErrorActionPreference = "Stop"

$WinDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinDir
$toolsDir = Join-Path $HOME "gemini\tools"
$plansDir = Join-Path $HOME "gemini\plans"
$binDir   = Join-Path $HOME ".local\bin"

$sourceMap = @(
    @{ Src = (Join-Path $WinDir   "agyp.py");      Dst = (Join-Path $toolsDir "agyp.py");   Bom = $false },
    @{ Src = (Join-Path $RepoRoot "core\patch_agy.py"); Dst = (Join-Path $toolsDir "patch_agy.py"); Bom = $false },
    @{ Src = (Join-Path $WinDir   "agyud.ps1");    Dst = (Join-Path $binDir   "agyud.ps1"); Bom = $true },
    @{ Src = (Join-Path $WinDir   "agyp.ps1");     Dst = (Join-Path $binDir   "agyp.ps1");  Bom = $true },
    @{ Src = (Join-Path $WinDir   "agyud.cmd");    Dst = (Join-Path $binDir   "agyud.cmd"); Bom = $false },
    @{ Src = (Join-Path $WinDir   "agyp.cmd");     Dst = (Join-Path $binDir   "agyp.cmd");  Bom = $false }
)

$missing = @()
foreach ($entry in $sourceMap) {
    if (-not (Test-Path -LiteralPath $entry.Src)) {
        $missing += $entry.Src
    }
}
if ($missing.Count -gt 0) {
    Write-Error ("[install] 未找到以下仓库源文件，请先 git clone 完整仓库后在本地执行 .\windows\install.ps1：`n  - " + ($missing -join "`n  - "))
    exit 1
}

New-Item -ItemType Directory -Force -Path $toolsDir, $plansDir, $binDir | Out-Null

$utf8Bom   = New-Object System.Text.UTF8Encoding $true
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

foreach ($entry in $sourceMap) {
    if ($entry.Bom) {
        $text = [System.IO.File]::ReadAllText($entry.Src, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        [System.IO.File]::WriteAllText($entry.Dst, $text, $utf8Bom)
    } else {
        Copy-Item -LiteralPath $entry.Src -Destination $entry.Dst -Force
    }
    Write-Host "[deploy] $($entry.Dst)" -ForegroundColor Cyan
}

# Ensure ~/.local/bin is in User PATH
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$pathParts = if ($userPath) { $userPath -split ";" | Where-Object { $_ -ne "" } } else { @() }
if (-not ($pathParts | Where-Object { $_ -ieq $binDir })) {
    $newPath = if ($userPath) { "$userPath;$binDir" } else { $binDir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    $env:Path = "$env:Path;$binDir"
}

# Ensure PowerShell profile defines agyud / agyp functions (avoids cmd Ctrl+C batch prompt)
if ($PROFILE) {
    $profileDir = Split-Path -Parent $PROFILE
    if ($profileDir -and -not (Test-Path -LiteralPath $profileDir)) {
        New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
    }
    $profileText = if (Test-Path -LiteralPath $PROFILE) {
        [System.IO.File]::ReadAllText($PROFILE, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
    } else {
        ""
    }
    $toAdd = @()
    if ($profileText -notmatch "(?m)^\s*function\s+agyud\b") {
        $toAdd += 'function agyud { & "$HOME\.local\bin\agyud.ps1" @args }'
    }
    if ($profileText -notmatch "(?m)^\s*function\s+agyp\b") {
        $toAdd += 'function agyp { & "$HOME\.local\bin\agyp.ps1" @args }'
    }
    if ($toAdd.Count -gt 0) {
        $sep = if ($profileText.Trim()) { "`r`n`r`n" } else { "" }
        $updatedProfile = $profileText.TrimEnd() + $sep + ($toAdd -join "`r`n") + "`r`n"
        [System.IO.File]::WriteAllText($PROFILE, $updatedProfile, $utf8NoBom)
        Write-Host "[profile] 已更新 $PROFILE" -ForegroundColor Cyan
    }
}

# Update AGENTS.md relay convention block
$agentsFile = Join-Path $HOME "gemini\AGENTS.md"
$block = @"
## 计划文件与接力规范

- **计划输出目录与命名**：所有实现计划统一保存在 ``$plansDir`` 目录下（如 ``$plansDir\YYYY-MM-DD-<主题>.md``），不要散落在其他目录。
- **实时勾选进度**：每完成当前计划文件中的 1 个步骤并修改完代码，必须立即将该步骤标记为 ``[x]``，并在其下方用 1 行简短备注写明修改的文件与验证结果，再进入下一步。
- **断点接力启动**：每次开始或接力执行任务时，先运行 ``git status -s`` 对照 ``$plansDir`` 下最新计划文件中的未勾选项（``[ ]``），跳过已完成的 ``[x]`` 步骤，直接从第一个未完成项继续。
"@
$existing = if (Test-Path -LiteralPath $agentsFile) {
    [System.IO.File]::ReadAllText($agentsFile, [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
} else {
    ""
}
if ($existing -match "## 计划文件与接力规范") {
    $updated = [regex]::Replace($existing, "(?s)## 计划文件与接力规范.*?(?=\r?\n## |\z)", { param($m) $block })
} else {
    $sep = if ($existing.Trim()) { "`r`n`r`n" } else { "" }
    $updated = $existing.TrimEnd() + $sep + $block
}
[System.IO.File]::WriteAllText($agentsFile, ($updated.TrimEnd() + "`r`n"), $utf8NoBom)

# Register scheduled keepalive task (compatible with PowerShell 5.1 & 7)
$pwshCmd = Get-Command pwsh -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$pwshPath = if ($pwshCmd) { $pwshCmd.Source } else { Join-Path $PSHOME "pwsh.exe" }
if (-not (Test-Path -LiteralPath $pwshPath)) {
    $pwshPath = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
}
$action   = New-ScheduledTaskAction -Execute $pwshPath -Argument "-NoLogo -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$binDir\agyp.ps1`" keepalive"
$trigger  = New-ScheduledTaskTrigger -Daily -At "10:00AM"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "AgypKeepalive" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Host "[OK] agy-extension Windows 环境部署完成（agyp.py、patch_agy.py、agyud/agyp 启动器、PATH、Profile、AGENTS.md、AgypKeepalive 定时任务）" -ForegroundColor Green
