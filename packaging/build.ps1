# Back up user data before packaging, restore after.
# PyInstaller COLLECT wipes the whole dist folder (Key, class records, lesson cache),
# so without this step every rebuild silently destroys the teacher's data.
# The restore puts the Key back, so the very last step wipes it again: a shipped
# dist must never carry a plaintext API key (see packaging/scrub_dist.py).
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads UTF-8 files without
# a BOM as ANSI, so Chinese comments/literals get mangled and can break the script.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
# App folder name follows the product name: "anan" + CJK for "assistant teacher".
$appName = "anan" + [char]0x52A9 + [char]0x6559
# Older folder names, so a rename never loses the teacher's Key and lesson cache.
# "Anan"+CJK was the spelling used through 2026-11-19 (capital A); CJK-only is older still.
$legacyAnan = "Anan" + [char]0x52A9 + [char]0x6559
# Previous product name, so a rename does not lose the teacher's Key and class records.
$legacyName = [char]0x6570 + [char]0x5B57 + [char]0x4EBA + [char]0x8BFE + [char]0x5802 + [char]0x52A9 + [char]0x6559
$dataDir = Join-Path $root ("dist\" + $appName + "\data")
$legacyAnanDir = Join-Path $root ("dist\" + $legacyAnan + "\data")
$legacyDir = Join-Path $root ("dist\" + $legacyName + "\data")
$stash = Join-Path $root ".tmp\dist-data-stash"

# A leftover stash means an earlier build died halfway: put it back before anything else.
if (Test-Path $stash) {
    if (-not (Test-Path $dataDir)) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $dataDir) -Force | Out-Null
        Move-Item $stash $dataDir
        Write-Host "Recovered leftover user data -> $dataDir"
    }
}
$hadData = (Test-Path $dataDir) -or (Test-Path $legacyAnanDir) -or (Test-Path $legacyDir)
$source = if (Test-Path $dataDir) { $dataDir } elseif (Test-Path $legacyAnanDir) { $legacyAnanDir } else { $legacyDir }
if ($hadData) {
    New-Item -ItemType Directory -Path (Split-Path -Parent $stash) -Force | Out-Null
    Move-Item $source $stash
    Write-Host "Backed up user data -> $stash"
}

# Use `python -m PyInstaller`: the uv-generated pyinstaller.exe trampoline can fail
# with "failed to canonicalize script path" when the project path has non-ASCII chars.
try {
    & (Join-Path $root ".venv\Scripts\python.exe") -m PyInstaller (Join-Path $root "packaging\digital-human.spec") --noconfirm
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit code $LASTEXITCODE)" }

    & (Join-Path $root ".venv\Scripts\python.exe") (Join-Path $root "packaging\post_build.py")
    if ($LASTEXITCODE -ne 0) { throw "post_build failed (exit code $LASTEXITCODE)" }
} finally {
    if ($hadData -and (Test-Path $stash)) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $dataDir) -Force | Out-Null
        Move-Item $stash $dataDir
        Write-Host "User data restored -> $dataDir"
        if (Test-Path (Join-Path $root ("dist\" + $legacyAnan))) {
            Write-Host "Note: old folder dist\$legacyAnan is now empty of data; delete it by hand to avoid a stale exe in dist."
        }
    }
}
if (-not $hadData) {
    Write-Host "Note: no data folder existed under dist before this build."
}

# Factory cleanup: wipe the Key that the restore just carried back, then assert
# nothing non-empty is left. Non-zero exit blocks the build on purpose.
& (Join-Path $root ".venv\Scripts\python.exe") (Join-Path $root "packaging\scrub_dist.py")
if ($LASTEXITCODE -ne 0) { throw "Factory cleanup failed: dist still carries a non-empty API key" }

# GitHub Release artifacts: zip without data/ + latest.json for the auto-updater.
& (Join-Path $root ".venv\Scripts\python.exe") (Join-Path $root "packaging\make_release.py")
if ($LASTEXITCODE -ne 0) { throw "Release packaging failed" }
