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


function Invoke-BundleEmbeddedSmokeTest {
  param(
    [Parameter(Mandatory)] [string] $Exe,
    [Parameter(Mandatory)] [string] $SessionRoot,
    [int] $TimeoutMs = 180000
  )
  $cwd = Join-Path $SessionRoot 'cwd'
  $data = Join-Path $SessionRoot 'data'
  $handshake = Join-Path $SessionRoot 'handshake'
  New-Item -ItemType Directory -Force $cwd,$data,$handshake | Out-Null
  $ready = Join-Path $handshake 'ready.json'
  $stop = Join-Path $handshake 'stop'
  $envNames = @('VEXORA_API_TOKEN','VEXORA_EMBED_PARENT_ORIGIN','VEXORA_EMBED_PARENT_PID',
                'VEXORA_DATA_DIR','VEXORA_DB_PATH','VEXORA_DEMO','VEXORA_UI_DIR')
  $oldEnv = @{}
  foreach ($key in $envNames) { $oldEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }
  $test = $null
  $http = $null
  $handler = $null
  $token = $null
  try {
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
      $bytes = [byte[]]::new(32)
      $random.GetBytes($bytes)
      $token = ([BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant()
    } finally { $random.Dispose() }
    $env:VEXORA_API_TOKEN = $token
    $env:VEXORA_EMBED_PARENT_ORIGIN = 'http://tauri.localhost'
    $env:VEXORA_EMBED_PARENT_PID = [string]$PID
    $env:VEXORA_DATA_DIR = $data
    foreach ($key in @('VEXORA_DB_PATH','VEXORA_DEMO','VEXORA_UI_DIR')) {
      [Environment]::SetEnvironmentVariable($key, $null, 'Process')
    }
    # Windows paths cannot contain literal quotes. Quote both paths because
    # the CI temp directory and the actual user profile may contain spaces.
    $arguments = @('--embedded-core','--ready-file',('"' + $ready + '"'),
                   '--stop-file',('"' + $stop + '"'))
    $test = Start-Process -FilePath $Exe -WorkingDirectory $cwd -ArgumentList $arguments -PassThru
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path -LiteralPath $ready -PathType Leaf)) {
      if ($test.HasExited) { throw "Embedded VEXORA exited before readiness (code $($test.ExitCode))." }
      if ($timer.ElapsedMilliseconds -ge $TimeoutMs) { throw 'Embedded VEXORA readiness timed out.' }
      Start-Sleep -Milliseconds 125
    }
    $readyText = Get-Content -LiteralPath $ready -Raw
    # Fail closed, without printing readiness content or the secret on error.
    if ($readyText.Contains($token)) { throw 'Embedded readiness unexpectedly contained a secret.' }
    try { $meta = $readyText | ConvertFrom-Json -AsHashtable } catch { throw 'Invalid embedded readiness JSON.' }
    if ($meta.Count -ne 3 -or $meta.protocol -ne 1 -or $meta.pid -le 0 -or
        $meta.url -isnot [string] -or $meta.url -cnotmatch '^http://127\.0\.0\.1:[1-9][0-9]{0,4}/$') {
      throw 'Invalid embedded readiness contract.'
    }
    try { $base = [Uri]::new($meta.url) } catch { throw 'Invalid embedded loopback URL.' }
    if ($base.Host -cne '127.0.0.1' -or $base.Scheme -cne 'http' -or
        $base.Port -lt 1 -or $base.Port -gt 65535 -or $base.AbsolutePath -cne '/' -or
        $base.Query -or $base.Fragment -or $base.UserInfo) {
      throw 'Invalid embedded loopback URL.'
    }

    # Use a direct HTTP client, with all proxies and redirects disabled.
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $http = [Net.Http.HttpClient]::new($handler)
    $http.Timeout = [TimeSpan]::FromSeconds(65)
    $statusUri = [Uri]::new($base, 'api/status')
    $unauthorized = $http.GetAsync($statusUri).GetAwaiter().GetResult()
    try {
      if ([int]$unauthorized.StatusCode -ne 401) { throw 'Embedded API accepted an anonymous request.' }
    } finally { $unauthorized.Dispose() }

    $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::Get, $statusUri)
    try {
      $request.Headers.Authorization = [Net.Http.Headers.AuthenticationHeaderValue]::new('Bearer', $token)
      $status = $http.SendAsync($request).GetAwaiter().GetResult()
      try {
        if ([int]$status.StatusCode -ne 200) { throw 'Authenticated embedded API smoke request failed.' }
        $statusText = $status.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        if ($statusText.Contains($token)) { throw 'Embedded API response unexpectedly contained a secret.' }
        $state = $statusText | ConvertFrom-Json -AsHashtable
        if ($state.mode -cne 'production' -or $state.counts.catalog -ne 0 -or $state.sources.live) {
          throw 'Embedded service did not start with isolated production state.'
        }
      } finally { $status.Dispose() }
    } finally { $request.Dispose() }

    $page = $http.GetAsync($base).GetAwaiter().GetResult()
    try {
      $html = $page.Content.ReadAsStringAsync().GetAwaiter().GetResult()
      if ([int]$page.StatusCode -ne 200 -or $html -notmatch 'VEXORA' -or $html.Contains($token) -or
          -not $page.Headers.Contains('Content-Security-Policy') -or
          (($page.Headers.GetValues('Content-Security-Policy') -join ' ') -notmatch 'frame-ancestors http://tauri\.localhost(?:;|$)') -or
          $page.Headers.Contains('X-Frame-Options')) {
        throw 'Embedded bundled UI or iframe ancestry policy is missing.'
      }
    } finally { $page.Dispose() }
    $asset = $http.GetAsync([Uri]::new($base, 'assets/vexora.svg')).GetAwaiter().GetResult()
    try {
      if ([int]$asset.StatusCode -ne 200 -or $asset.Content.ReadAsStringAsync().GetAwaiter().GetResult() -notmatch '<svg') {
        throw 'Embedded bundled logo asset is missing.'
      }
    } finally { $asset.Dispose() }

    # Require genuine bundled recognition from the exact release EXE, even
    # on a runner with no independently installed OCR engine or language packs.
    function Invoke-OcrApi([string]$Path,$Body=$null,[int]$Expected=200) {
      $method=if ($null -eq $Body) {[Net.Http.HttpMethod]::Get} else {[Net.Http.HttpMethod]::Post}
      $req=[Net.Http.HttpRequestMessage]::new($method,[Uri]::new($base,$Path))
      try {
        $req.Headers.Authorization=[Net.Http.Headers.AuthenticationHeaderValue]::new('Bearer',$token)
        if ($null -ne $Body) {
          $req.Content=[Net.Http.StringContent]::new(($Body | ConvertTo-Json -Depth 10 -Compress),[Text.Encoding]::UTF8,'application/json')
        }
        $res=$http.SendAsync($req).GetAwaiter().GetResult()
        try {
          $raw=$res.Content.ReadAsStringAsync().GetAwaiter().GetResult()
          if ($raw.Contains($token)) { throw 'Bundled OCR response contained a bearer credential.' }
          if ([int]$res.StatusCode -ne $Expected) {
            $safeCode='unavailable'
            try {
              $detail=($raw | ConvertFrom-Json -AsHashtable).detail
              if ($detail -is [string] -and $detail -match '\[(worker_(?:timeout|exit|import_engine|initialize_engine|models|dll_directory|validate_image|recognize|write_result|output|launch|unavailable)|models_missing|pillow_missing|temp_not_local|temp_unavailable)\]$') {
                $safeCode=$Matches[1]
              }
            } catch {}
            Write-Host ("Bundled OCR API failure: HTTP " + [int]$res.StatusCode + "; status=" + $safeCode)
            throw 'Bundled OCR API smoke failed.'
          }
          return ($raw | ConvertFrom-Json -AsHashtable)
        } finally {$res.Dispose()}
      } finally {$req.Dispose()}
    }
    $caps=Invoke-OcrApi 'api/ocr/capabilities'
    # Whitelisted probe status only, never a screenshot, recognition text,
    # token, process arguments or arbitrary exception message.
    Write-Host ('Bundled OCR capability: ' + (@{
      image=$caps.image; engine=$caps.engine; languages=$caps.languages
      status=$caps.bundled_status; exitCode=$caps.bundled_exit_code
    } | ConvertTo-Json -Compress))
    if (-not $caps.image -or $caps.engine -cne 'bundled-tesseract' -or
        -not ($caps.languages -contains 'rus') -or -not ($caps.languages -contains 'eng')) {
      throw 'Packaged EXE lacks verified offline Russian/English OCR.'
    }
    $fixture=Join-Path $SessionRoot 'synthetic-ocr.png'
    & python (Join-Path $PSScriptRoot 'Make-OcrFixture.py') $fixture
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic OCR image could not be created.' }
    $capture=Invoke-OcrApi 'api/ocr/preview' @{server='Phoenix';image_base64=[Convert]::ToBase64String([IO.File]::ReadAllBytes($fixture))}
    Write-Host ('Bundled OCR synthetic preview summary: ' + (@{
      engine=$capture.engine;mode=$capture.mode;candidateCount=$capture.candidates.Count
      expectedMatches=@($capture.candidates | Where-Object {($_.name -ceq 'Бронежилет' -and $_.price -eq 12000) -or ($_.name -ceq 'Кроссовки' -and $_.price -eq 250000)}).Count
    } | ConvertTo-Json -Compress))
    if ($capture.engine -cne 'bundled-tesseract' -or $capture.mode -cne 'screenshot' -or
        $capture.candidates.Count -ne 2 -or
        @($capture.candidates | Where-Object {$_.name -ceq 'Бронежилет' -and $_.price -eq 12000}).Count -ne 1 -or
        @($capture.candidates | Where-Object {$_.name -ceq 'Кроссовки' -and $_.price -eq 250000}).Count -ne 1) {
      throw 'Bundled OCR did not recognize the synthetic Russian fixture correctly.'
    }
    $before=Invoke-OcrApi 'api/status'
    if ($before.counts.catalog -ne 0 -or $before.sources.live) { throw 'OCR preview unexpectedly persisted data.' }
    $commit=@{server='Phoenix';mode=$capture.mode;capture_hash=$capture.capture_hash;preview_proof=$capture.preview_proof;
      observed_at=[DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ");confirmed=$false;
      rows=@($capture.candidates | ForEach-Object {@{name=$_.name;price=$_.price;quantity=1}})}
    $null=Invoke-OcrApi 'api/ocr/commit' $commit 422
    $commit.confirmed=$true
    $saved=Invoke-OcrApi 'api/ocr/commit' $commit
    if ($saved.accepted -ne 2) { throw 'Reviewed OCR observations were not saved.' }
    $repeated=Invoke-OcrApi 'api/ocr/commit' $commit
    if (-not $repeated.duplicate_capture -or $repeated.accepted -ne 0) { throw 'Duplicate OCR capture was not rejected.' }
    $items=Invoke-OcrApi 'api/catalog?server=Phoenix'
    foreach ($item in @($items)) {
      $evidence=Invoke-OcrApi ('api/analytics/'+[Uri]::EscapeDataString($item.item_id))
      if ($evidence.sales.Count -ne 0 -or $null -ne $evidence.evidence.current_min_price -or
          $evidence.listings.Count -ne 1 -or $evidence.listings[0].source -cne 'manual:screenshot-ocr' -or
          $evidence.listings[0].active) { throw 'OCR data was not isolated as unverified manual observations.' }
    }
    Write-Host 'Exact portable EXE passed bundled offline Cyrillic OCR, review, duplicate and provenance smoke.'

    New-Item -ItemType File -Path $stop -Force | Out-Null
    if (-not $test.WaitForExit(20000)) { throw 'Embedded VEXORA did not stop gracefully.' }
    if ($test.ExitCode -ne 0) { throw "Embedded VEXORA exited with code $($test.ExitCode)." }
    if (Test-Path -LiteralPath $ready) { throw 'Embedded readiness marker was not removed after exit.' }
    Write-Host 'Single-file release EXE passed embedded-core authentication, UI and graceful-stop smoke test.'
  } finally {
    if ($null -ne $test) {
      # On any failure, signal normal teardown first, then forcibly terminate
      # the bootloader process tree if it did not stop. No general process kill.
      if (-not (Test-Path -LiteralPath $stop)) {
        New-Item -ItemType File -Path $stop -Force -ErrorAction SilentlyContinue | Out-Null
      }
      if (-not $test.HasExited -and -not $test.WaitForExit(5000)) {
        & taskkill.exe /PID $test.Id /T /F 2>$null | Out-Null
        [void]$test.WaitForExit(10000)
      }
      $test.Dispose()
    }
    if ($null -ne $http) { $http.Dispose() }
    elseif ($null -ne $handler) { $handler.Dispose() }
    foreach ($key in $envNames) {
      [Environment]::SetEnvironmentVariable($key, $oldEnv[$key], 'Process')
    }
    $token = $null
  }
}

Push-Location $Root
try {
  & (Join-Path $PSScriptRoot 'Prepare-PortableOCR.ps1')
  if ($LASTEXITCODE -ne 0) { throw 'Portable OCR preparation failed.' }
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
    '--hidden-import','tesserocr','--hidden-import','tesserocr.tesserocr','--additional-hooks-dir',(Join-Path $Root 'desktop/pyinstaller-hooks'),
    '--add-data',"$(Join-Path $Root 'build/ocr-data/runtime');vexora-ocr-data",
    '--add-data',"$(Join-Path $Root 'ui\dist');ui/dist",
    '--add-data',"$(Join-Path $Root 'vexora\migrations');vexora/migrations",
    '--add-data',"$(Join-Path $Root 'desktop\assets');desktop/assets"
  )
  # Keep the installer and unpacked ZIP efficient, with their bundled DLLs.
  & python @PyInstallerCommon --onedir --name VEXORA --distpath $Portable --workpath (Join-Path $Build 'work-onedir') --specpath $Build $NativeEntry
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $App 'VEXORA.exe'))) { throw 'Windows one-folder bundle was not built.' }
  Invoke-BundleSmokeTest -Exe (Join-Path $App 'VEXORA.exe') -WorkingDirectory $App
  & python (Join-Path $PSScriptRoot 'smoke_screen_pipe.py') (Join-Path $App 'VEXORA.exe')
  if ($LASTEXITCODE -ne 0) { throw 'Packaged one-folder screen OCR pipe smoke failed.' }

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
    & python (Join-Path $PSScriptRoot 'Probe-PackagedOCR.py') $smokeExe
    if ($LASTEXITCODE -ne 0) { throw 'Direct packaged OCR probe or archive preflight failed.' }
    & python (Join-Path $PSScriptRoot 'smoke_screen_pipe.py') $smokeExe
    if ($LASTEXITCODE -ne 0) { throw 'Direct packaged single-file screen OCR pipe smoke failed.' }
    Invoke-BundleEmbeddedSmokeTest -Exe $smokeExe -SessionRoot (Join-Path $smokeRoot 'embedded') -TimeoutMs 180000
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
