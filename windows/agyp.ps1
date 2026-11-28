[Console]::InputEncoding  = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding           = [System.Text.UTF8Encoding]::new($false)

$WinDir    = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgyudPs1  = Join-Path $WinDir "agyud.ps1"
$GeminiDir = Join-Path $HOME ".gemini"
$PoolDir   = Join-Path $GeminiDir "agyp-pool"
$StateFile = Join-Path $PoolDir ".current_account"
New-Item -ItemType Directory -Force -Path $PoolDir | Out-Null

function Export-AccountSnapshot([string]$Name) {
    if (-not $Name) { Write-Host "[agyp] Usage: agyp save <name>" -ForegroundColor Red; exit 1 }
    $files = Get-ChildItem -LiteralPath $GeminiDir -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @(".json", ".db") }
    if (-not $files) { Write-Host "[agyp] No credential files found in $GeminiDir" -ForegroundColor Red; exit 1 }
    $bundle = @{}
    foreach ($f in $files) { $bundle[$f.Name] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($f.FullName)) }
    $json = $bundle | ConvertTo-Json -Compress
    $b64  = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
    [IO.File]::WriteAllText((Join-Path $PoolDir "$Name.b64"), $b64, [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($StateFile, $Name, [Text.UTF8Encoding]::new($false))
    Write-Host "[agyp] Saved session snapshot: $Name.b64" -ForegroundColor Green
}

function Import-AccountSnapshot([string]$Name) {
    $snap = Join-Path $PoolDir "$Name.b64"
    if (-not (Test-Path -LiteralPath $snap)) { Write-Host "[agyp] Snapshot not found: $Name" -ForegroundColor Red; return $false }
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((Get-Content -LiteralPath $snap -Raw).Trim()))
    $obj  = $json | ConvertFrom-Json
    foreach ($prop in $obj.PSObject.Properties) {
        [IO.File]::WriteAllBytes((Join-Path $GeminiDir $prop.Name), [Convert]::FromBase64String($prop.Value))
    }
    [IO.File]::WriteAllText($StateFile, $Name, [Text.UTF8Encoding]::new($false))
    Write-Host "[agyp] Switched active account -> $Name" -ForegroundColor Cyan
    return $true
}

$cmd = if ($args.Count -gt 0) { $args[0] } else { "" }
$rest = if ($args.Count -gt 1) { $args[1..($args.Count - 1)] } else { @() }

switch ($cmd) {
    "save" { Export-AccountSnapshot ($rest | Select-Object -First 1); exit 0 }
    "use"  { if (Import-AccountSnapshot ($rest | Select-Object -First 1)) { exit 0 } else { exit 1 } }
    "list" {
        $cur = if (Test-Path $StateFile) { (Get-Content $StateFile -Raw).Trim() } else { "none" }
        $snaps = Get-ChildItem -LiteralPath $PoolDir -Filter "*.b64" | ForEach-Object { $_.BaseName }
        Write-Host "[agyp] Active: $cur | Pool: $($snaps -join ', ')" -ForegroundColor Green
        exit 0
    }
    "run" {
        $snaps = Get-ChildItem -LiteralPath $PoolDir -Filter "*.b64" | Sort-Object Name | ForEach-Object { $_.BaseName }
        if (-not $snaps) { & $AgyudPs1 @rest; exit $LASTEXITCODE }
        foreach ($acc in $snaps) {
            Import-AccountSnapshot $acc | Out-Null
            & $AgyudPs1 @rest
            if ($LASTEXITCODE -eq 0) { exit 0 }
            Write-Host "[agyp] Account $acc exited with code $LASTEXITCODE, failing over..." -ForegroundColor Yellow
        }
        exit 1
    }
    default {
        & $AgyudPs1 @args
        exit $LASTEXITCODE
    }
}
