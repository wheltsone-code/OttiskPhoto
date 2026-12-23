param([string]$Version = '2.2.0')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$projectRoot = Split-Path $PSScriptRoot -Parent
$distribution = Join-Path $projectRoot 'dist'
$executable = Join-Path $distribution 'OttiskPhoto.exe'
if ((Test-Path -LiteralPath (Join-Path $distribution "$Version/OttiskPhoto.exe")) -and
    (!(Test-Path -LiteralPath $executable) -or (Get-Item -LiteralPath $executable).VersionInfo.ProductVersion -ne "$Version.0")) {
    $executable = Join-Path $distribution "$Version/OttiskPhoto.exe"
}
$baseArchive = Join-Path $distribution 'OttiskPhoto-1.2.0-Windows-x64.zip'
$targetArchive = Join-Path $distribution "OttiskPhoto-$Version-Windows-x64.zip"
# Reviewed for 2.2.0: UI and printing changes do not alter the converter runtime.
# Inkscape/Ghostscript binaries, licences and corresponding source links remain
# identical to the already distributed 1.2.0 base archive.
if ($Version -ne '2.2.0') { throw 'Review the base runtime and release notes before packaging another version.' }
if ((Get-Item -LiteralPath $executable).VersionInfo.ProductVersion -ne "$Version.0") { throw 'EXE version mismatch' }
Copy-Item -LiteralPath $baseArchive -Destination $targetArchive -Force
$archive = [IO.Compression.ZipFile]::Open($targetArchive, [IO.Compression.ZipArchiveMode]::Update)
try {
    $releaseFiles = @{
        'OttiskPhoto.exe' = $executable
        'CHANGELOG.md' = Join-Path $projectRoot 'CHANGELOG.md'
        'MULTIPROJECT_REPORT.md' = Join-Path $projectRoot 'MULTIPROJECT_REPORT.md'
        'MULTIPROJECT_PLAN.md' = Join-Path $projectRoot 'MULTIPROJECT_PLAN.md'
        'TIFF_REPORT.md' = Join-Path $projectRoot 'TIFF_REPORT.md'
        'OPERATOR_PRINT_REPORT.md' = Join-Path $projectRoot 'OPERATOR_PRINT_REPORT.md'
        'PRINTER_UPDATE_REPORT.md' = Join-Path $projectRoot 'PRINTER_UPDATE_REPORT.md'
        'PRINT_COLOR_REPORT.md' = Join-Path $projectRoot 'PRINT_COLOR_REPORT.md'
    }
    foreach ($name in $releaseFiles.Keys) {
        $entry = $archive.GetEntry($name)
        if ($entry) { $entry.Delete() }
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $releaseFiles[$name], $name)
    }
    $readme = $archive.GetEntry('README.txt')
    if ($readme) { $readme.Delete() }
    $entry = $archive.CreateEntry('README.txt')
    $writer = [IO.StreamWriter]::new($entry.Open(), [Text.UTF8Encoding]::new($false))
    try {
        $writer.Write(([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'WORKSPACE_RELEASE_README.txt'), [Text.Encoding]::UTF8)).Replace('{{VERSION}}', $Version))
    } finally { $writer.Dispose() }
} finally { $archive.Dispose() }
$archive = [IO.Compression.ZipFile]::OpenRead($targetArchive)
try {
    foreach ($name in @('OttiskPhoto.exe','import-module/inkscape/bin/inkscape.com','import-module/ghostscript/bin/gswin64c.exe')) {
        if (!$archive.GetEntry($name)) { throw "Missing package component: $name" }
    }
    $stream = $archive.GetEntry('OttiskPhoto.exe').Open()
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $archivedHash = [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-','') }
    finally { $stream.Dispose(); $hasher.Dispose() }
    if ($archivedHash -ne (Get-FileHash -LiteralPath $executable -Algorithm SHA256).Hash) { throw 'Archived EXE differs from tested EXE' }
} finally { $archive.Dispose() }
$hashLines = foreach ($path in @($executable,$targetArchive)) {
    $hash = Get-FileHash -LiteralPath $path -Algorithm SHA256
    '{0}  {1}' -f $hash.Hash.ToLowerInvariant(), [IO.Path]::GetFileName($path)
}
$hashLines | Set-Content -LiteralPath (Join-Path $distribution "CHECKSUMS-$Version.txt") -Encoding ASCII
Get-Item -LiteralPath $executable,$targetArchive | Select-Object Name,Length
$hashLines
