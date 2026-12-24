$pwshExe = Join-Path $PSHOME "pwsh.exe"
if (Test-Path -LiteralPath $pwshExe) {
    $env:AGYP_PWSH = $pwshExe
}

$pyCmd = Get-Command python -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -notlike "*\WindowsApps\python.exe" } | Select-Object -First 1
if ($pyCmd) {
    $py = $pyCmd.Source
} else {
    $pyLauncher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $py = if ($pyLauncher) { $pyLauncher.Source } else { $null }
}

if (-not $py) {
    Write-Error "[agyp] 未找到 Python 3，请先安装 Python 并加入 PATH。"
    exit 1
}

$scriptPath = Join-Path $HOME "gemini\tools\agyp.py"
if ($py -like "*\py.exe") {
    & $py -3 $scriptPath @args
} else {
    & $py $scriptPath @args
}
exit $LASTEXITCODE
