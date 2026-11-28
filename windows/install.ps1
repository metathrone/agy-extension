Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force -ErrorAction SilentlyContinue
$WinDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BinDir = Join-Path $HOME ".local\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

foreach ($t in @("agyud", "agyp")) {
    if (Test-Path (Join-Path $WinDir "$t.ps1")) {
        $cmd = "@echo off`r`nchcp 65001 >nul`r`npowershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$WinDir\$t.ps1`" %*`r`nexit /b %ERRORLEVEL%`r`n"
        [System.IO.File]::WriteAllText((Join-Path $BinDir "$t.cmd"), $cmd, [System.Text.UTF8Encoding]::new($false))
    }
}

$Funcs = @("function agyud { & `"$WinDir\agyud.ps1`" @args }", "function agyp { & `"$WinDir\agyp.ps1`" @args }")
$Docs = [Environment]::GetFolderPath("MyDocuments")
$Profiles = @($PROFILE, (Join-Path $Docs "WindowsPowerShell\Microsoft.PowerShell_profile.ps1"), (Join-Path $Docs "PowerShell\Microsoft.PowerShell_profile.ps1")) | Select-Object -Unique
foreach ($pf in $Profiles) {
    $d = Split-Path $pf -Parent
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    if (-not (Test-Path $pf)) { New-Item -ItemType File -Force -Path $pf | Out-Null }
    $c = (Get-Content -LiteralPath $pf -Raw -ErrorAction SilentlyContinue)
    foreach ($fn in $Funcs) {
        $name = ($fn -split "\s+")[1]
        if ($c -match "(?m)^function $name\b.*$") { $c = [regex]::Replace($c, "(?m)^function $name\b.*$", $fn) }
        else { $c = ($c + "`r`n" + $fn).TrimStart() }
    }
    Set-Content -LiteralPath $pf -Value $c -Encoding UTF8
}
Write-Host "[DONE] Windows agy-extension installed!" -ForegroundColor Green
