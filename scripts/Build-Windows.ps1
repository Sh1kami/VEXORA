[CmdletBinding()]
param(
  [ValidatePattern('^\d+\.\d+\.\d+$')]
  [string] $Version = '0.1.0',
  [switch] $SkipInstaller,
  [switch] $SkipUIBuild
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Use Windows to produce a Windows VEXORA bundle.' }
$Root = (Resolve-Path (Split-Path -Parent $PSScriptRoot)).Path
$Build = Join-Path $Root 'build\windows'
$Out = Join-Path $Root 'dist\release'
$Portable = Join-Path $Build 'portable'
$App = Join-Path $Portable 'VEXORA'
$Icon = Join-Path $Root 'desktop\assets\vexora.ico'
$NativeEntry = Join-Path $Root 'desktop\launcher.py'
Push-Location $Root
try {
  if (-not $SkipUIBuild) {
    Push-Location (Join-Path $Root 'ui')
    try {
      & npm.cmd ci --no-audit --no-fund
      if ($LASTEXITCODE -ne 0) { throw 'npm ci failed.' }
      & npm.cmd run build
      if ($LASTEXITCODE -ne 0) { throw 'Vite build failed.' }
    } finally { Pop-Location }
  }
  foreach ($path in @($Icon, $NativeEntry, 'ui\dist\index.html', 'vexora\migrations')) {
    if (-not (Test-Path $path)) { throw "Required build input missing: $path" }
  }
  New-Item -ItemType Directory -Force $Build,$Out,$Portable | Out-Null
  $PyInstallerArgs = @(
    '-m','PyInstaller','--noconfirm','--clean','--windowed','--name','VEXORA',
    '--distpath',$Portable,'--workpath',(Join-Path $Build 'work'),'--specpath',$Build,
    '--paths',$Root,'--icon',$Icon,
    '--collect-data','webview','--collect-submodules','uvicorn','--collect-submodules','vexora',
    '--hidden-import','pystray._win32','--collect-data','tzdata',
    '--add-data',"$(Join-Path $Root 'ui\dist');ui/dist",
    '--add-data',"$(Join-Path $Root 'vexora\migrations');vexora/migrations",
    '--add-data',"$(Join-Path $Root 'desktop\assets');desktop/assets",
    $NativeEntry
  )
  & python @PyInstallerArgs
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $App 'VEXORA.exe'))) { throw 'Windows bundle was not built.' }

  # A GUI-subsystem process does not reliably block PowerShell's call operator.
  $test = Start-Process -FilePath (Join-Path $App 'VEXORA.exe') -ArgumentList '--smoke-test' -PassThru
  if (-not $test.WaitForExit(60000)) {
    Stop-Process -Id $test.Id -Force
    throw 'Bundled VEXORA did not complete its smoke test within 60 seconds.'
  }
  if ($test.ExitCode -ne 0) { throw "Bundled VEXORA smoke test failed ($($test.ExitCode))." }

  $zip = Join-Path $Out "VEXORA-$Version-Windows-x64.zip"
  Compress-Archive -LiteralPath $App -DestinationPath $zip -CompressionLevel Optimal -Force
  $artifacts = @($zip)
  if (-not $SkipInstaller) {
    $compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $iscc = if ($compiler) { $compiler.Source } else { Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
    if (-not (Test-Path $iscc)) { throw 'Inno Setup 6 not found. Install it or use -SkipInstaller.' }
    & $iscc "/DAppVersion=$Version" "/DPortablePath=$App" "/DOutputPath=$Out" (Join-Path $PSScriptRoot 'VEXORA.iss')
    $setup = Join-Path $Out "VEXORA-$Version-Setup.exe"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $setup)) { throw 'Windows installer was not built.' }
    $artifacts += $setup
  }
  $checksums = foreach ($path in $artifacts) {
    "$( (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() )  $(Split-Path -Leaf $path)"
  }
  Set-Content -LiteralPath (Join-Path $Out 'SHA256SUMS.txt') -Value $checksums -Encoding ascii
  Write-Host "Windows artifacts and SHA256SUMS: $Out"
} finally {
  Pop-Location
}
