# Windows Terminal UTF-8 encoding guard (compatible with PowerShell 5.1 & 7)
[Console]::InputEncoding  = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding           = [System.Text.UTF8Encoding]::new($false)

$WinDir      = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot    = Split-Path -Parent $WinDir
$PatchScript = Join-Path $RepoRoot "core\patch_agy.py"
if (-not (Test-Path -LiteralPath $PatchScript)) {
    $PatchScript = Join-Path $HOME "gemini\tools\patch_agy.py"
}
$MarkerFile  = Join-Path $HOME ".gemini\antigravity-cli\.last_patched_mtime"

function Resolve-RealAgyBinary {
    $cmd = Get-Command agy -CommandType Application, ExternalScript -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { return $null }
    $p = $cmd.Source
    for ($i = 0; $i -lt 5; $i++) {
        if (-not (Test-Path -LiteralPath $p)) { break }
        $item = Get-Item -LiteralPath $p -Force
        if ($item.LinkType -eq "SymbolicLink") {
            $lt = if ($item.PSObject.Properties["LinkTarget"]) { $item.LinkTarget } else { $item.Target | Select-Object -First 1 }
            if ($lt) {
                $p = if ([IO.Path]::IsPathRooted($lt)) { $lt } else { Join-Path (Split-Path $p -Parent) $lt }
                continue
            }
        }
        $ext = [IO.Path]::GetExtension($p).ToLowerInvariant()
        if ($ext -eq ".exe") {
            $shim = [IO.Path]::ChangeExtension($p, ".shim")
            if (Test-Path -LiteralPath $shim) {
                $m = Select-String -LiteralPath $shim -Pattern '^\s*path\s*=\s*"?([^"\r\n]+)"?' | Select-Object -First 1
                if ($m -and (Test-Path -LiteralPath $m.Matches[0].Groups[1].Value)) {
                    $p = $m.Matches[0].Groups[1].Value
                    continue
                }
            }
            break
        }
        if ($ext -in @(".cmd", ".bat", ".ps1")) {
            $baseDir = Split-Path $p -Parent
            $raw = Get-Content -LiteralPath $p -Raw -ErrorAction SilentlyContinue
            if ($raw) {
                $exp = $raw.Replace("%~dp0\", "$baseDir\").Replace("%~dp0", "$baseDir\").Replace('$PSScriptRoot', $baseDir)
                $m = [regex]::Match($exp, '["'']([^"''\r\n]+?\.exe)["'']|([^\s"''\r\n]+?\.exe)', 'IgnoreCase')
                if ($m.Success) {
                    $cand = [Environment]::ExpandEnvironmentVariables($(if ($m.Groups[1].Value) { $m.Groups[1].Value } else { $m.Groups[2].Value }))
                    if (Test-Path -LiteralPath $cand) {
                        $p = $cand
                        continue
                    }
                }
            }
        }
        break
    }
    return $p
}

function Invoke-PythonPatch {
    param([string[]]$ExtraArgs = @())
    $env:PYTHONUTF8 = "1"
    $py = Get-Command python -CommandType Application -ErrorAction SilentlyContinue |
          Where-Object { $_.Source -notlike "*\WindowsApps\python.exe" } | Select-Object -First 1
    if ($py) {
        & $py.Source $PatchScript @ExtraArgs
        $script:PatchExitCode = $LASTEXITCODE
        return
    }
    $pyl = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pyl) {
        & $pyl.Source -3 $PatchScript @ExtraArgs
        $script:PatchExitCode = $LASTEXITCODE
        return
    }
    Write-Host "[agyud] Python 3 not found in PATH." -ForegroundColor Red
    $script:PatchExitCode = 1
}

function Set-LocalProxyEnv {
    if ($env:AGY_DISABLE_AUTO_PROXY -eq "1") { return }
    $explicit = if ($env:AGY_PROXY_URL) { $env:AGY_PROXY_URL.Trim() } else { "" }
    if ($explicit) {
        $env:http_proxy = $explicit; $env:https_proxy = $explicit
        $env:HTTP_PROXY = $explicit; $env:HTTPS_PROXY = $explicit
        $env:no_proxy = "localhost,127.0.0.1,::1"; $env:NO_PROXY = "localhost,127.0.0.1,::1"
        return
    }
    $hasProxy = $false
    foreach ($k in @("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")) {
        if ([Environment]::GetEnvironmentVariable($k)) { $hasProxy = $true; break }
    }
    if ($hasProxy) {
        $np = if ($env:NO_PROXY) { $env:NO_PROXY } elseif ($env:no_proxy) { $env:no_proxy } else { "" }
        if ($np -match "socks|://") {
            $env:no_proxy = "localhost,127.0.0.1,::1"; $env:NO_PROXY = "localhost,127.0.0.1,::1"
        }
        return
    }
    $candidates = @(
        @(7890, "http"), @(7897, "http"), @(6152, "http"),
        @(7891, "socks5"), @(1080, "socks5"), @(10808, "socks5")
    )
    foreach ($pair in $candidates) {
        $port = $pair[0]; $scheme = $pair[1]
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $iar = $client.BeginConnect("127.0.0.1", $port, $null, $null)
            if ($iar.AsyncWaitHandle.WaitOne(50, $false) -and $client.Connected) {
                $client.EndConnect($iar)
                $u = "${scheme}://127.0.0.1:$port"
                $su = "socks5://127.0.0.1:$port"
                $env:http_proxy = $u; $env:https_proxy = $u
                $env:HTTP_PROXY = $u; $env:HTTPS_PROXY = $u
                $env:all_proxy = $su; $env:ALL_PROXY = $su
                $env:no_proxy = "localhost,127.0.0.1,::1"; $env:NO_PROXY = "localhost,127.0.0.1,::1"
                return
            }
        } catch {
        } finally {
            $client.Close()
        }
    }
}

if ($args.Count -gt 0 -and $args[0] -eq "--patch-only") {
    $rest = if ($args.Count -gt 1) { $args[1..($args.Count - 1)] } else { @() }
    $script:PatchExitCode = 0
    Invoke-PythonPatch -ExtraArgs (@("--ensure", "--soft") + $rest)
    exit $script:PatchExitCode
}

Set-LocalProxyEnv

if ($env:AGYUD_SKIP_PATCH -ne "1") {
    $realBin = Resolve-RealAgyBinary
    if ($realBin -and (Test-Path -LiteralPath $realBin)) {
        $epoch = [datetime]::SpecifyKind([datetime]'1970-01-01T00:00:00', [DateTimeKind]::Utc)
        $curMtime = [string][int64][Math]::Floor(((Get-Item -LiteralPath $realBin).LastWriteTimeUtc - $epoch).TotalSeconds)
        $savedMtime = if (Test-Path -LiteralPath $MarkerFile) { (Get-Content -LiteralPath $MarkerFile -Raw).Trim() } else { "" }
        if ($curMtime -ne $savedMtime) {
            Write-Host "[agyud] Detected agy update or unpatched binary, patching..." -ForegroundColor Cyan
            $script:PatchExitCode = 0
            Invoke-PythonPatch -ExtraArgs @("--ensure", "--soft")
            if ($script:PatchExitCode -ne 0) { exit $script:PatchExitCode }
        }
    }
}

$agyExec = Get-Command agy -CommandType Application, ExternalScript -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $agyExec) { Write-Host "[agyud] agy not found in PATH." -ForegroundColor Red; exit 1 }
& $agyExec.Source --dangerously-skip-permissions @args
exit $LASTEXITCODE
