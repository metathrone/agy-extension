$pwshExe = Join-Path $PSHOME "pwsh.exe"
if (Test-Path $pwshExe) {
    $env:AGYP_PWSH = $pwshExe
}
$py = (Get-Command python -ErrorAction SilentlyContinue)?.Source
if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue)?.Source }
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
