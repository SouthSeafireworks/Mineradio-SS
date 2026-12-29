$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $here
python -m PyInstaller --noconfirm --clean --onefile --console `
  --optimize 2 `
  --name ncbl-report `
  --distpath "$here\dist" `
  --workpath "$here\build" `
  --specpath "$here" `
  "$here\report_cli.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Built: $here\dist\ncbl-report.exe"
