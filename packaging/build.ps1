param(
    [Parameter(Mandatory = $true)]
    [string]$Version,
    [string]$PythonExecutable = "python"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

& $PythonExecutable tools\build.py --version $Version
if ($LASTEXITCODE -ne 0) {
    throw "The package build failed."
}
