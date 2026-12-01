param(
    [ValidateSet("AkarinVS")]
    [string]$Variant = "AkarinVS",
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Release",
    [string]$ArtifactsDir = "artifacts",
    [int]$Jobs = 0,
    [switch]$SkipFfmpeg,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

if ($Jobs -le 0) { $Jobs = [Environment]::ProcessorCount }

$buildArgs = @((Join-Path $PSScriptRoot "build_akarin_native.py"),
    "--out-dir", (Join-Path $ArtifactsDir "native/win-x64"))
if ($Configuration -eq "Release") { $buildArgs += "--release" }
$buildArgs += "--jobs", $Jobs
if ($SkipFfmpeg) { $buildArgs += "--skip-ffmpeg" }
if ($Clean) { $buildArgs += "--rebuild-ffmpeg" }
& python @buildArgs
if ($LASTEXITCODE -ne 0) { throw "$Variant native build failed" }
& dotnet build (Join-Path $RepoRoot "LsmasSharp.slnx") -c $Configuration
if ($LASTEXITCODE -ne 0) { throw "Managed build failed" }
