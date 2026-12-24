[CmdletBinding()]
param(
  [switch] $Demo,
  [switch] $Telegram,
  [switch] $Desktop,
  [switch] $CheckConfig,
  [switch] $IdentifyId,
  [switch] $BuildUI
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
  if (($CheckConfig -or $IdentifyId) -and -not $Telegram) { throw '-CheckConfig and -IdentifyId require -Telegram.' }
  if ($CheckConfig -and $IdentifyId) { throw 'Choose -CheckConfig or -IdentifyId, not both.' }
  if ($Telegram -and $Desktop) { throw 'Choose -Telegram or -Desktop, not both.' }
  # Parse plain VEXORA_KEY=value, never Invoke-Expression or dot-source secrets.
  if (Test-Path '.env') {
    foreach ($line in [System.IO.File]::ReadLines((Join-Path $Root '.env'))) {
      if ($line -match '^(VEXORA_[A-Z0-9_]+)=(.*)$' -and
          $null -eq [Environment]::GetEnvironmentVariable($Matches[1], 'Process')) {
        [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process')
      }
    }
  }
  if ($Demo) { $env:VEXORA_DEMO = '1' }
  if (-not (Test-Path '.venv\Scripts\python.exe')) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
      & py -3 -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
      if ($LASTEXITCODE -ne 0) { throw 'Python 3.12+ is required.' }
      & py -3 -m venv .venv
    } else {
      & python -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
      if ($LASTEXITCODE -ne 0) { throw 'Python 3.12+ is required.' }
      & python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Cannot create virtual environment.' }
  }
  $Python = Join-Path $Root '.venv\Scripts\python.exe'
  $files = @('requirements.txt')
  if ($Desktop) { $files += 'desktop\requirements.txt' }
  foreach ($file in $files) {
    $hash = (Get-FileHash $file -Algorithm SHA256).Hash
    $marker = if ($file -eq 'requirements.txt') { '.venv\.vexora-core-requirements' } else { '.venv\.vexora-desktop-requirements' }
    if (-not (Test-Path $marker) -or (Get-Content $marker -Raw).Trim() -ne $hash) {
      & $Python -m pip install -r $file
      if ($LASTEXITCODE -ne 0) { throw "Cannot install $file." }
      Set-Content -LiteralPath $marker -Value $hash
    }
  }
  if ($Telegram) {
    if ($CheckConfig) { & $Python -m vexora.telegram_bot --check-config }
    elseif ($IdentifyId) { & $Python -m vexora.telegram_bot --identify-id }
    else { & $Python -m vexora.telegram_bot }
    exit $LASTEXITCODE
  }
  if ($BuildUI -or -not (Test-Path 'ui\dist\index.html')) {
    Push-Location (Join-Path $Root 'ui')
    try {
      & npm.cmd ci --no-audit --no-fund
      if ($LASTEXITCODE -ne 0) { throw 'npm ci failed.' }
      & npm.cmd run build
      if ($LASTEXITCODE -ne 0) { throw 'Vite build failed.' }
    } finally { Pop-Location }
  }
  if ($Desktop) { & $Python -m desktop.launcher }
  else { & $Python -m vexora }
  exit $LASTEXITCODE
} finally {
  Pop-Location
}
