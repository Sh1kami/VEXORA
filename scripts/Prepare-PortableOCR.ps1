# Build-time only. All downloaded bytes are pinned and verified before
# installation or packaging; no runtime downloads or user OS changes.
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Portable OCR package requires Windows x64 Python 3.12.' }
$root=(Resolve-Path (Split-Path -Parent $PSScriptRoot)).Path
$pin=Get-Content -LiteralPath (Join-Path $root 'desktop/ocr-assets.json') -Raw | ConvertFrom-Json
$work=Join-Path $root 'build/ocr-data'
$downloads=Join-Path $work 'downloads'
$runtime=Join-Path $work 'runtime'
$models=Join-Path $runtime 'tessdata'
$licenses=Join-Path $runtime 'licenses'
New-Item -ItemType Directory -Force $downloads,$models,$licenses | Out-Null
& python -c "import struct,sys; assert sys.version_info[:2]==(3,12) and struct.calcsize('P')==8"
if ($LASTEXITCODE -ne 0) { throw 'Expected Python 3.12 x64.' }

function Get-PinnedFile([string]$Url,[string]$Path,[long]$Size,[string]$Sha) {
  if ($Sha -cnotmatch '^[a-f0-9]{64}$' -or $Size -lt 1 -or -not $Url.StartsWith('https://')) {
    throw 'Invalid OCR asset pin.'
  }
  function Test-Pin([string]$File) {
    return ((Test-Path -LiteralPath $File -PathType Leaf) -and
      (Get-Item -LiteralPath $File).Length -eq $Size -and
      (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash.ToLowerInvariant() -ceq $Sha)
  }
  if (Test-Path -LiteralPath $Path) {
    if (-not (Test-Pin $Path)) { throw 'Cached OCR asset failed integrity check; remove the invalid build cache manually.' }
    return
  }
  $partial=$Path+'.partial-'+[Guid]::NewGuid().ToString('N')
  try {
    Invoke-WebRequest -Uri $Url -OutFile $partial -TimeoutSec 120
    if (-not (Test-Pin $partial)) { throw 'Downloaded OCR asset failed integrity check.' }
    Move-Item -LiteralPath $partial -Destination $Path
  } finally {
    if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
  }
}

if ($pin.wheel.name -cne 'tesserocr-2.13.0-cp312-cp312-win_amd64.whl' -or
    $pin.wheel.url -cnotmatch '^https://files\.pythonhosted\.org/packages/[a-z0-9/]+/tesserocr-2\.13\.0-cp312-cp312-win_amd64\.whl$' -or
    $pin.models_commit -cnotmatch '^[a-f0-9]{40}$') {
  throw 'Unexpected OCR wheel/model pin.'
}
$wheel=Join-Path $downloads $pin.wheel.name
Get-PinnedFile $pin.wheel.url $wheel $pin.wheel.size $pin.wheel.sha256
$base='https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/'+$pin.models_commit+'/'
if ((($pin.models.name | Sort-Object) -join ',') -cne 'eng.traineddata,rus.traineddata') { throw 'Unexpected OCR language selection.' }
foreach ($model in $pin.models) {
  Get-PinnedFile ($base+$model.name) (Join-Path $models $model.name) $model.size $model.sha256
}
if ($pin.model_license.name -cne 'LICENSE') { throw 'Unexpected OCR model license.' }
Get-PinnedFile ($base+'LICENSE') (Join-Path $licenses 'tessdata-fast-LICENSE.txt') $pin.model_license.size $pin.model_license.sha256
# Install only a verified official wheel, no pip network fallback or deps.
& python -m pip install --no-index --no-deps --force-reinstall $wheel
if ($LASTEXITCODE -ne 0) { throw 'Pinned portable OCR wheel installation failed.' }
& python (Join-Path $PSScriptRoot 'Extract-OcrLicenses.py') $wheel (Join-Path $licenses 'wheel')
if ($LASTEXITCODE -ne 0) { throw 'Could not retain the OCR dependency license notices.' }
Copy-Item -LiteralPath (Join-Path $root 'desktop/ocr-assets.json') -Destination (Join-Path $runtime 'assets.json') -Force
Write-Host 'Verified and prepared pinned offline Russian/English OCR runtime for packaging.'
