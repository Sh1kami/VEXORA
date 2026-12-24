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
$Portable = Join-Path $Build 'onedir'
$App = Join-Path $Portable 'VEXORA'
$OneFileDist = Join-Path $Build 'onefile'
$OneFileName = "VEXORA-$Version-Portable"
$Icon = Join-Path $Root 'desktop\assets\vexora.ico'
$NativeEntry = Join-Path $Root 'desktop\launcher.py'

function Invoke-BundleSmokeTest {
  param(
    [Parameter(Mandatory)] [string] $Exe,
    [Parameter(Mandatory)] [string] $WorkingDirectory,
    [int] $TimeoutMs = 60000
  )
  # A GUI-subsystem process does not reliably block PowerShell's call operator.
  # PyInstaller's onefile parent waits for its unpacked application child.
  $test = Start-Process -FilePath $Exe -WorkingDirectory $WorkingDirectory -ArgumentList '--smoke-test' -PassThru
  try {
    if (-not $test.WaitForExit($TimeoutMs)) {
      & taskkill.exe /PID $test.Id /T /F | Out-Null
      throw "Bundled VEXORA did not complete its smoke test within $TimeoutMs ms."
    }
    if ($test.ExitCode -ne 0) { throw "Bundled VEXORA smoke test failed ($($test.ExitCode))." }
  } finally {
    $test.Dispose()
  }
}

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
  New-Item -ItemType Directory -Force $Build,$Out,$Portable,$OneFileDist | Out-Null
  $PyInstallerCommon = @(
    '-m','PyInstaller','--noconfirm','--clean','--windowed',
    '--paths',$Root,'--icon',$Icon,
    '--collect-data','webview','--collect-submodules','uvicorn','--collect-submodules','vexora',
    '--hidden-import','pystray._win32','--collect-data','tzdata',
    '--add-data',"$(Join-Path $Root 'ui\dist');ui/dist",
    '--add-data',"$(Join-Path $Root 'vexora\migrations');vexora/migrations",
    '--add-data',"$(Join-Path $Root 'desktop\assets');desktop/assets"
  )
  # Keep the installer and unpacked ZIP efficient, with their bundled DLLs.
  & python @PyInstallerCommon --onedir --name VEXORA --distpath $Portable --workpath (Join-Path $Build 'work-onedir') --specpath $Build $NativeEntry
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $App 'VEXORA.exe'))) { throw 'Windows one-folder bundle was not built.' }
  Invoke-BundleSmokeTest -Exe (Join-Path $App 'VEXORA.exe') -WorkingDirectory $App

  # True single executable: Python, native modules, frontend, migrations and
  # assets are contained inside the exe and unpacked by its bootloader.
  & python @PyInstallerCommon --onefile --name $OneFileName --distpath $OneFileDist --workpath (Join-Path $Build 'work-onefile') --specpath $Build $NativeEntry
  $builtExe = Join-Path $OneFileDist "$OneFileName.exe"
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $builtExe -PathType Leaf)) { throw 'Standalone Windows executable was not built.' }
  $singleExe = Join-Path $Out "$OneFileName.exe"
  Copy-Item -LiteralPath $builtExe -Destination $singleExe -Force

  # Reproduce an arbitrary download/launcher location. Execute an exact copy
  # of the release EXE, alone in its own directory, from a different empty
  # working directory and with a dedicated writable OS temporary directory.
  $smokeRoot = Join-Path ([IO.Path]::GetTempPath()) ("vexora-onefile-smoke-" + [Guid]::NewGuid().ToString('N'))
  $smokeExeDir = Join-Path $smokeRoot 'download'
  $smokeCwd = Join-Path $smokeRoot 'separate-cwd'
  $smokeTemp = Join-Path $smokeRoot 'runtime-temp'
  $smokeProfile = Join-Path $smokeRoot 'isolated-profile'
  $envNames = @('TEMP','TMP','PYTHONPATH','VEXORA_DATA_DIR','VEXORA_DB_PATH','PYINSTALLER_RESET_ENVIRONMENT')
  $oldEnv = @{}
  foreach ($key in $envNames) { $oldEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }
  try {
    New-Item -ItemType Directory -Force $smokeExeDir,$smokeCwd,$smokeTemp,$smokeProfile | Out-Null
    $smokeExe = Join-Path $smokeExeDir "$OneFileName.exe"
    Copy-Item -LiteralPath $singleExe -Destination $smokeExe
    if (@(Get-ChildItem -LiteralPath $smokeExeDir -Force).Count -ne 1) { throw 'Portable smoke folder contains unexpected files.' }
    if (@(Get-ChildItem -LiteralPath $smokeCwd -Force).Count -ne 0) { throw 'Portable smoke working directory is not empty.' }
    if ((Get-FileHash -LiteralPath $smokeExe -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $singleExe -Algorithm SHA256).Hash) {
      throw 'Portable smoke file differs from the release file.'
    }
    $env:TEMP = $smokeTemp
    $env:TMP = $smokeTemp
    [Environment]::SetEnvironmentVariable('PYTHONPATH', $null, 'Process')
    $env:VEXORA_DATA_DIR = $smokeProfile
    [Environment]::SetEnvironmentVariable('VEXORA_DB_PATH', $null, 'Process')
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    Invoke-BundleSmokeTest -Exe $smokeExe -WorkingDirectory $smokeCwd -TimeoutMs 180000
    Write-Host "Single-file release executable passed isolated launch and core/UI smoke test."
  } finally {
    foreach ($key in $envNames) {
      [Environment]::SetEnvironmentVariable($key, $oldEnv[$key], 'Process')
    }
    if (Test-Path -LiteralPath $smokeRoot) {
      Remove-Item -LiteralPath $smokeRoot -Recurse -Force
    }
  }

  $zip = Join-Path $Out "VEXORA-$Version-Windows-x64.zip"
  Compress-Archive -LiteralPath $App -DestinationPath $zip -CompressionLevel Optimal -Force
  $artifacts = @($singleExe, $zip)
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
