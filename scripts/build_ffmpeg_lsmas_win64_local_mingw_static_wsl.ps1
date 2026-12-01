[CmdletBinding()]
param(
    [string]$OutputDir,
    [int]$Jobs = 0,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$buildArgs = @((Join-Path $PSScriptRoot "build_akarin_native.py"), "--ffmpeg-only")
if ($OutputDir) { $buildArgs += "--ffmpeg-prefix", $OutputDir }
if ($Jobs -gt 0) { $buildArgs += "--jobs", $Jobs }
if ($Clean) { $buildArgs += "--rebuild-ffmpeg" }
& python @buildArgs
if ($LASTEXITCODE -ne 0) { throw "Akarin FFmpeg build failed with exit code $LASTEXITCODE" }
