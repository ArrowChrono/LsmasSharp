param(
    [string]$LsmasWorksDir,
    [string]$LsmasWorksRepo,
    [string]$LsmasWorksRef,
    [string]$LsmasWorksRefLabel,
    [string]$FfmpegPrefix,
    [string]$OutDir,
    [switch]$Release
)

$ErrorActionPreference = "Stop"
$buildArgs = @((Join-Path $PSScriptRoot "build_akarin_native.py"), "--skip-ffmpeg")
foreach ($option in @{
    "--lsmas-works-dir" = $LsmasWorksDir
    "--lsmas-works-repo" = $LsmasWorksRepo
    "--lsmas-works-ref" = $LsmasWorksRef
    "--lsmas-works-ref-label" = $LsmasWorksRefLabel
    "--ffmpeg-prefix" = $FfmpegPrefix
    "--out-dir" = $OutDir
}.GetEnumerator()) {
    if ($option.Value) { $buildArgs += $option.Key, $option.Value }
}
if ($Release) { $buildArgs += "--release" }
& python @buildArgs
if ($LASTEXITCODE -ne 0) { throw "Akarin native build failed with exit code $LASTEXITCODE" }
