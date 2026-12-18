param(
    [string]$PythonExecutable
)

$ErrorActionPreference = "Stop"

if ($env:OS -ne "Windows_NT") { throw "The release must be built on Windows x64." }
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$VersionLine = Get-Content "src\copilot\__init__.py" |
    Where-Object { $_ -match '^__version__\s*=' } |
    Select-Object -First 1
if ($VersionLine -notmatch '["'']([^"'']+)["'']') {
    throw "Could not read the Meeting Copilot version."
}
$Version = $Matches[1]

function Get-PythonInfo {
    param([string]$Executable)

    $VersionAndBits = & $Executable -c `
        "import struct, sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); print(struct.calcsize('P') * 8)"
    if ($LASTEXITCODE -ne 0) {
        throw "The selected Python executable could not be run: $Executable"
    }
    $Result = @($VersionAndBits)
    if ($Result.Count -ne 2) {
        throw "Could not determine the selected Python version and architecture."
    }
    [PSCustomObject]@{
        Version = $Result[0].ToString().Trim()
        Bits = $Result[1].ToString().Trim()
    }
}

if ($PythonExecutable) {
    $BuildPython = (Get-Command $PythonExecutable -ErrorAction Stop).Source
} else {
    $BuildPython = $null
    $PythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($PythonLauncher) {
        foreach ($CandidateVersion in @("3.14", "3.11")) {
            $Resolved = & py "-$CandidateVersion" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $Resolved) {
                $BuildPython = @($Resolved)[-1].ToString().Trim()
                break
            }
        }
    }
    if (-not $BuildPython) {
        $PythonOnPath = Get-Command python -ErrorAction SilentlyContinue
        if ($PythonOnPath) {
            $BuildPython = $PythonOnPath.Source
        }
    }
}

if (-not $BuildPython) {
    throw "Python 3.11 or 3.14 x64 is required to build the Windows release."
}

$PythonInfo = Get-PythonInfo $BuildPython
if ($PythonInfo.Version -notin @("3.11", "3.14")) {
    throw "Python $($PythonInfo.Version) is not a tested build runtime. Use Python 3.11 or 3.14 x64."
}
if ($PythonInfo.Bits -ne "64") {
    throw "A 64-bit Python 3.11 or 3.14 installation is required."
}
Write-Host "Build Python: $(& $BuildPython --version) ($($PythonInfo.Bits)-bit)"

$WorkRoot = Join-Path $env:TEMP ("MeetingCopilot-build-" + [guid]::NewGuid().ToString("N"))
$Venv = Join-Path $WorkRoot ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"
$OutputRoot = Join-Path $WorkRoot "dist"
$BuildRoot = Join-Path $WorkRoot "work"
$ReleaseRoot = Join-Path $Root "dist"
$ArchiveName = "MeetingCopilot-$Version-win-x64.zip"
$ArchivePath = Join-Path $ReleaseRoot $ArchiveName
$PreviousAppData = $env:APPDATA
$PreviousLocalAppData = $env:LOCALAPPDATA

try {
    New-Item -ItemType Directory -Path $WorkRoot -Force | Out-Null
    & $BuildPython -m venv $Venv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the clean Python $($PythonInfo.Version) environment."
    }

    & $Python -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw "Could not install pinned packaging tools." }
    & $Python -m pip install -e ".[dev,audio,stt-local,stt-cloud,llm,ui]"
    if ($LASTEXITCODE -ne 0) { throw "Could not install application dependencies." }

    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "The project tests failed." }

    & $Python -m PyInstaller --clean --noconfirm `
        --distpath $OutputRoot --workpath $BuildRoot packaging\meeting_copilot.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

    $AppFolder = Join-Path $OutputRoot "MeetingCopilot"
    $Executable = Join-Path $AppFolder "MeetingCopilot.exe"
    if (-not (Test-Path $Executable -PathType Leaf)) {
        throw "PyInstaller did not create MeetingCopilot.exe."
    }
    if (-not (Get-ChildItem -LiteralPath $AppFolder -Filter "vcruntime140.dll" -File -Recurse |
        Select-Object -First 1)) {
        throw "The package is missing vcruntime140.dll; install the current VC++ runtime on the build PC."
    }
    $BundledConfig = Get-ChildItem -LiteralPath $AppFolder -Filter "config.toml" -File -Recurse |
        Select-Object -First 1
    $DefaultConfigHash = (Get-FileHash -LiteralPath (Join-Path $Root "config.toml") -Algorithm SHA256).Hash
    $BundledConfigHash = if ($BundledConfig) {
        (Get-FileHash -LiteralPath $BundledConfig.FullName -Algorithm SHA256).Hash
    }
    if (-not $BundledConfig -or $BundledConfigHash -ne $DefaultConfigHash) {
        throw "The packaged config.toml is missing or differs from the repository default."
    }

    $Forbidden = Get-ChildItem -LiteralPath $AppFolder -Force -Recurse |
        Where-Object {
            $_.Name -match '^\.env($|\.)' -or
            $_.Name -match '^(ui-settings\.json|deepgram-usage\.json|first-run-complete)$' -or
            $_.Name -eq "model.bin" -or
            $_.Extension -in @(".wav", ".jsonl", ".log")
        }
    if ($Forbidden) {
        throw "Personal or secret data was found in the application bundle: $($Forbidden.FullName -join ', ')"
    }

    $env:APPDATA = Join-Path $WorkRoot "test-appdata"
    $env:LOCALAPPDATA = Join-Path $WorkRoot "test-local-appdata"
    New-Item -ItemType Directory -Path $env:APPDATA, $env:LOCALAPPDATA -Force | Out-Null
    $SelfTestProcess = Start-Process -FilePath $Executable `
        -ArgumentList "--selftest" -Wait -PassThru
    if ($SelfTestProcess.ExitCode -ne 0) {
        $SelfTestLog = Join-Path $env:LOCALAPPDATA "MeetingCopilot\logs\selftest.log"
        $SelfTestDetails = if (Test-Path $SelfTestLog) { Get-Content $SelfTestLog -Raw } else { "No self-test log was created." }
        throw "The packaged self-test failed with exit code $($SelfTestProcess.ExitCode):`n$SelfTestDetails"
    }

    $SizeMB = [math]::Round((Get-ChildItem -LiteralPath $AppFolder -Recurse -File |
        Measure-Object Length -Sum).Sum / 1MB, 1)
    Write-Host "Unpacked size: $SizeMB MB"
    if ($SizeMB -gt 230) {
        throw "The package is too large: $SizeMB MB (limit 230 MB)."
    }

    $env:APPDATA = $PreviousAppData
    $env:LOCALAPPDATA = $PreviousLocalAppData
    New-Item -ItemType Directory -Path $ReleaseRoot -Force | Out-Null
    if (Test-Path $ArchivePath) {
        Remove-Item -LiteralPath $ArchivePath -Force
    }
    Compress-Archive -LiteralPath $AppFolder, (Join-Path $Root "README.md") `
        -DestinationPath $ArchivePath `
        -CompressionLevel Optimal
    $ArchiveSizeMB = [math]::Round((Get-Item -LiteralPath $ArchivePath).Length / 1MB, 1)
    Write-Host "ZIP size: $ArchiveSizeMB MB"
    if ($ArchiveSizeMB -gt 110) {
        throw "The ZIP package is too large: $ArchiveSizeMB MB (limit 110 MB)."
    }
    $Hash = (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$ArchivePath.sha256" -Value "$Hash  $ArchiveName" -Encoding ascii
    Write-Host "Release: $ArchivePath"
    Write-Host "SHA-256: $Hash"
}
finally {
    $env:APPDATA = $PreviousAppData
    $env:LOCALAPPDATA = $PreviousLocalAppData
    if (Test-Path -LiteralPath $WorkRoot) {
        Remove-Item -LiteralPath $WorkRoot -Recurse -Force
    }
}
