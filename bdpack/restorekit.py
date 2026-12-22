"""Restore kit placed on every disc — using only Windows' own tools.

Whoever receives the disc (court, lawyer, expert witness) can, without
installing any software:
  * open the parts in Windows Explorer (ZIP, Deflate);
  * `RESTORE.cmd`: PowerShell 5.1 + .NET `System.IO.Compression`, built into
    Windows, finds the parts, asks for a disc change when needed, joins the
    original file, verifies SHA-1 per part and for the whole file, and writes
    a restore log (restore_log.txt) to the target folder;
  * `MANUAL-JOIN.cmd`: if PowerShell is restricted (GPO / Constrained Language
    Mode), does the same job with only Windows' `tar.exe` (Windows 10 1803+)
    and `certutil`.

v4 (2026-11-28): intermediate file, hashing while streaming (single read),
per-part raw digest check, top-level error handling, immediate logging,
PowerShell-free path.
v5 (2026-11-29): digest algorithm SHA-1 (manifest keys sha1 / ham_sha1); the
sha256 keys of older manifests are still read and checked with their own
algorithm.
v6 (2026-11-30): file names, scripts and README on the disc are in English
(RESTORE.cmd, restore.ps1, MANUAL-JOIN.cmd, README.txt); part name inside the
ZIP is <file>.partNNNN; manifest.json keys are English (format_version 4).
Internal records (compression_record.json) keep their keys, and `manifest_en`
translates them when writing to disc. Older disc manifests (Turkish keys) are
still read by the kits.
"""
from __future__ import annotations

import json
from pathlib import Path

RESTORE_PS1_NAME = "restore.ps1"
RESTORE_CMD_NAME = "RESTORE.cmd"
MANUAL_JOIN_NAME = "MANUAL-JOIN.cmd"
README_NAME = "README.txt"
REBUILD_NAME = "rebuild.py"            # parity discs only
RESTORE_LOG_NAME = "restore_log.txt"
PARTIAL_SUFFIX = ".partial"
# Turkish-named kit files of v5 and earlier (deleted when rewriting into the same folder)
_OLD_KIT_FILES = ("restore.py", "geri_yukle.ps1", "GERI-YUKLE.cmd", "ELLE-BIRLESTIR.cmd",
                  "OKUBENI.txt")

RESTORE_PS1 = r'''<#
bdpack restore (Windows PowerShell 5.1 or later; no extra software needed)

Double-click: RESTORE.cmd
Manual:       powershell -ExecutionPolicy Bypass -File restore.ps1 [-Target FOLDER] [-Search FOLDER,...] [-Unattended]

Exit codes: 0 done · 2 SHA-1/size mismatch · 3 missing part · 4 no target folder
            5 read/unexpected error · 6 PowerShell restricted (use MANUAL-JOIN.cmd)
#>
param(
    [string]$Target = "",
    [string[]]$Search = @(),
    [switch]$Unattended
)

$ErrorActionPreference = "Stop"
# Keep non-ASCII file names intact when output is redirected (log, automation)
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false) } catch {}

if ($ExecutionContext.SessionState.LanguageMode -ne "FullLanguage") {
    Write-Host "PowerShell is running in restricted (Constrained Language) mode on this computer."
    Write-Host "Run MANUAL-JOIN.cmd from the same folder instead (it uses only tar and certutil)."
    exit 6
}
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

# Called with -File, "-Search a,b" arrives as one string: split on comma/semicolon
$Search = @($Search | ForEach-Object { $_ -split "[,;]" } | Where-Object { $_ })
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Interactive = -not $Unattended -and [Environment]::UserInteractive
$Block = 8MB
$script:Pending = New-Object System.Collections.Generic.List[string]
$script:LogPath = $null
$Utf8Bom = New-Object Text.UTF8Encoding($true)

function Write-Log([string]$m) {
    Write-Host $m
    $line = ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $m)
    if ($script:LogPath) {
        try { [IO.File]::AppendAllText($script:LogPath, $line + "`r`n", $Utf8Bom) } catch {}
    } else {
        $script:Pending.Add($line)
    }
}

function Start-Log([string]$path) {
    $script:LogPath = $path
    try {
        [IO.File]::AppendAllText($path, (($script:Pending -join "`r`n") + "`r`n"), $Utf8Bom)
    } catch {}
    $script:Pending.Clear()
}

function Get-Hex($bytes) { return ([BitConverter]::ToString($bytes) -replace "-", "").ToLower() }

function Test-Writable([string]$folder) {
    try {
        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        $p = Join-Path $folder ".bdpack_write_test"
        [IO.File]::WriteAllBytes($p, [byte[]](1))
        Remove-Item -LiteralPath $p -Force
        return $true
    } catch { return $false }
}

function Select-Target([long]$required) {
    $t = $Target
    if (-not $t) {
        $t = Join-Path $Here "restored"
        if (-not (Test-Writable $t)) {
            Write-Host "This disc is read-only; choose the folder to write the files to."
            $t = ""
            if ($Interactive) {
                try {
                    Add-Type -AssemblyName System.Windows.Forms
                    $d = New-Object System.Windows.Forms.FolderBrowserDialog
                    $d.Description = "Choose the folder for the restored files"
                    $d.ShowNewFolderButton = $true
                    $owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true}
                    if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $t = $d.SelectedPath }
                    $owner.Dispose()
                } catch {
                    $t = Read-Host "Folder path (e.g. C:\restore)"
                }
            }
            if (-not $t) { return $null }
        }
    }
    if (-not (Test-Writable $t)) { Write-Host "Cannot write to the target folder: $t"; return $null }
    $full = (Resolve-Path -LiteralPath $t).Path
    try {
        $free = (New-Object IO.DriveInfo([IO.Path]::GetPathRoot($full))).AvailableFreeSpace
        if ($free -lt $required) {
            Write-Host ("WARNING: free space on the target is {0:N1} GB, {1:N1} GB is needed." -f ($free / 1e9), ($required / 1e9))
            if (-not $Interactive) { return $null }
            if ((Read-Host "Continue anyway? (y/n)") -ne "y") { return $null }
        }
    } catch {
        Write-Host "Free space could not be checked (may be a network folder); continuing."
    }
    return $full
}

function Find-Part([string]$name) {
    $roots = @()
    $roots += $Search
    $roots += $Here
    $parent = Split-Path -Parent $Here
    if ($parent) { $roots += $parent }
    foreach ($r in $roots) {
        if (-not $r -or -not (Test-Path -LiteralPath $r)) { continue }
        $p = Join-Path $r $name
        if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
        foreach ($sub in (Get-ChildItem -LiteralPath $r -Directory -ErrorAction SilentlyContinue)) {
            $p = Join-Path $sub.FullName $name
            if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
        }
    }
    foreach ($dr in [IO.DriveInfo]::GetDrives()) {
        if (-not $dr.IsReady) { continue }
        $p = Join-Path $dr.RootDirectory.FullName $name
        if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    }
    return $null
}

function Wait-Part($part) {
    while ($true) {
        $p = Find-Part $part.name
        if ($p) { return $p }
        Write-Log ("Part not found: {0}  (disc {1})" -f $part.name, $part.disc)
        if (-not $Interactive) { return $null }
        $y = Read-Host ("Insert disc {0} and press Enter (q to quit)" -f $part.disc)
        if ($y -eq "q") { return $null }
        Start-Sleep -Seconds 2
    }
}

# Discs made before bdpack v6 carry Turkish manifest keys: map them to the English names
$LegacyKeys = @{
    surum = "format_version"; arac = "tool"; dava = "case"; disk = "disc"
    disk_sayisi = "disc_count"; olusturma_utc = "created_utc"; bicim = "format"
    kaynaklar = "sources"; parcalar = "parts"; ad = "name"; bayt = "size"
    baslangic = "offset"; uzunluk = "length"; ham_sha1 = "raw_sha1"; ham_sha256 = "raw_sha256"
}
function ConvertTo-English($o) {
    if ($o -is [System.Array]) { return , @($o | ForEach-Object { ConvertTo-English $_ }) }
    if ($o -isnot [System.Management.Automation.PSCustomObject]) { return $o }
    $n = [ordered]@{}
    foreach ($p in $o.PSObject.Properties) {
        $k = $(if ($LegacyKeys.ContainsKey($p.Name)) { $LegacyKeys[$p.Name] } else { $p.Name })
        $n[$k] = ConvertTo-English $p.Value
    }
    return [PSCustomObject]$n
}

# Digest from the manifest: sha1 first (bdpack v5+), else sha256 (older). Returns @(alg, value)
function Get-Digest($o, [string]$prefix) {
    foreach ($a in @("sha1", "sha256")) {
        $v = $o.PSObject.Properties[$prefix + $a]
        if ($v -and $v.Value) { return @($a, ([string]$v.Value).ToLower()) }
    }
    return @($null, $null)
}
function New-Digest([string]$a) {
    if ($a -eq "sha256") { return [Security.Cryptography.SHA256]::Create() }
    return [Security.Cryptography.SHA1]::Create()
}
function Get-DigestName([string]$a) { if ($a -eq "sha256") { return "SHA-256" } return "SHA-1" }

function Get-FileDigest([string]$path, [string]$label, [string]$alg) {
    $h = New-Digest $alg
    $fs = [IO.File]::OpenRead($path)
    try {
        $buf = New-Object byte[] $Block
        $total = [Math]::Max(1, $fs.Length); $done = 0L; $last = [DateTime]::MinValue
        while (($n = $fs.Read($buf, 0, $buf.Length)) -gt 0) {
            [void]$h.TransformBlock($buf, 0, $n, $null, 0)
            $done += $n
            if (((Get-Date) - $last).TotalSeconds -ge 1) {
                $last = Get-Date
                Write-Progress -Activity $label -PercentComplete ([int]($done * 100 / $total))
            }
        }
        [void]$h.TransformFinalBlock($buf, 0, 0)
        Write-Progress -Activity $label -Completed
        return (Get-Hex $h.Hash)
    } finally { $fs.Close(); $h.Dispose() }
}

# Restores one source file. Returns 0 done, 2 digest/size mismatch, 3 missing part
function Restore-Source($src, [string]$targetDir) {
    $dest = Join-Path $targetDir $src.name
    $partial = "$dest.partial"
    $total = [long]$src.size
    $parts = @($src.parts)
    Write-Log ("== {0}  ({1:N0} bytes, {2} parts)" -f $src.name, $total, $parts.Count)
    $alg, $expected = Get-Digest $src ""
    $hasDigest = [bool]$expected
    $dName = Get-DigestName $alg
    if ((Test-Path -LiteralPath $dest) -and ((Get-Item -LiteralPath $dest).Length -eq $total)) {
        if (-not $hasDigest) {
            Write-Log "   already present (same size; no digest recorded) - skipped"; return 0
        }
        if ((Get-FileDigest $dest "Checking existing file" $alg) -eq $expected) {
            Write-Log "   already present and $dName OK - skipped"; return 0
        }
        Write-Log "   a file with the same name exists in the target but its $dName differs; it will not be overwritten, output goes to .partial"
    }
    $whole = $(if ($hasDigest) { New-Digest $alg } else { $null })
    $out = [IO.File]::Create($partial)
    $buf = New-Object byte[] $Block
    $done = 0L; $t0 = Get-Date; $last = [DateTime]::MinValue
    $status = 0
    try {
        $i = 0
        foreach ($part in $parts) {
            $i++
            $p = Wait-Part $part
            if (-not $p) { $status = 3; break }
            $size = (Get-Item -LiteralPath $p).Length
            if ($size -ne [long]$part.size) {
                Write-Log ("   !! size mismatch: {0} ({1:N0} <> {2:N0} bytes) - disc {3}" -f $p, $size, [long]$part.size, $part.disc)
                $status = 2; break
            }
            $pAlg, $pExp = Get-Digest $part "raw_"
            $partHash = $(if ($pExp) { New-Digest $pAlg } else { $null })
            $partBytes = 0L
            $zip = [IO.Compression.ZipFile]::OpenRead($p)
            try {
                if ($zip.Entries.Count -ne 1) {
                    Write-Log ("   !! {0}: {1} entries, 1 expected" -f $p, $zip.Entries.Count)
                    $status = 2; break
                }
                $st = $zip.Entries[0].Open()
                try {
                    while (($n = $st.Read($buf, 0, $buf.Length)) -gt 0) {
                        $out.Write($buf, 0, $n)
                        if ($whole) { [void]$whole.TransformBlock($buf, 0, $n, $null, 0) }
                        if ($partHash) { [void]$partHash.TransformBlock($buf, 0, $n, $null, 0) }
                        $done += $n; $partBytes += $n
                        if (((Get-Date) - $last).TotalSeconds -ge 1) {
                            $last = Get-Date
                            $speed = $done / [Math]::Max(((Get-Date) - $t0).TotalSeconds, 0.001)
                            $left = ($total - $done) / [Math]::Max($speed, 1)
                            Write-Progress -Activity ("Restoring: {0}" -f $src.name) `
                                -PercentComplete ([int]([Math]::Min(100, $done * 100 / [Math]::Max(1, $total)))) `
                                -Status ("part {0}/{1} · {2:N2} / {3:N2} GB · {4:N0} MB/s · ~{5:N0} min left" -f `
                                    $i, $parts.Count, ($done / 1e9), ($total / 1e9), ($speed / 1e6), ($left / 60))
                        }
                    }
                } finally { $st.Close() }
            } finally { $zip.Dispose() }
            $ph = ""
            if ($partHash) {
                [void]$partHash.TransformFinalBlock($buf, 0, 0)
                $ph = Get-Hex $partHash.Hash
                $partHash.Dispose()
            }
            if ($part.length -and $partBytes -ne [long]$part.length) {
                Write-Log ("   !! {0}: extracted {1:N0} bytes, expected {2:N0} - disc {3}" -f $part.name, $partBytes, [long]$part.length, $part.disc)
                $status = 2; break
            }
            if ($pExp -and $ph -ne $pExp) {
                Write-Log ("   !! {0}: content {1} mismatch - disc {2} may be damaged, repair it with dvdisaster" -f $part.name, (Get-DigestName $pAlg), $part.disc)
                $status = 2; break
            }
            Write-Log ("   part {0}/{1} OK: {2}" -f $i, $parts.Count, $p)
        }
    } finally {
        $out.Close()
        Write-Progress -Activity "Restoring" -Completed
    }
    if ($status -eq 3) {
        Remove-Item -LiteralPath $partial -Force -ErrorAction SilentlyContinue
        Write-Log "Stopped because a part is missing. Insert the missing disc and run RESTORE.cmd again."
        return 3
    }
    if ($status -ne 0) {
        Write-Log "   The incomplete file was not given the evidence file name: $partial"
        return $status
    }
    $size = (Get-Item -LiteralPath $partial).Length
    if ($size -ne $total) { Write-Log ("   !! size differs: {0:N0} <> {1:N0}" -f $size, $total); return 2 }
    if (-not $hasDigest) {
        if (Test-Path -LiteralPath $dest) {
            Write-Log "   a file with the same name exists in the target; the joined file was kept as .partial: $partial"
            return 2
        }
        Move-Item -LiteralPath $partial -Destination $dest
        Write-Log ("   done: {0:N0} bytes (no digest recorded - verification was off during compression; only the size was checked)" -f $size)
        return 0
    }
    [void]$whole.TransformFinalBlock($buf, 0, 0)
    $digest = Get-Hex $whole.Hash
    $whole.Dispose()
    if ($digest -ne $expected) {
        Write-Log "   !! $dName MISMATCH · expected: $expected · found: $digest"
        Write-Log "   The file was not given the evidence file name: $partial"
        return 2
    }
    if (Test-Path -LiteralPath $dest) {
        Write-Log "   a different file with the same name exists in the target; the verified file was kept as .partial: $partial"
        return 2
    }
    Move-Item -LiteralPath $partial -Destination $dest
    Write-Log "   $dName OK: $digest"
    return 0
}

$result = 0
try {
    $man = ConvertTo-English (Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $Here "manifest.json") | ConvertFrom-Json)
    Write-Log ("bdpack restore · {0} · case: {1} · this disc: {2}" -f $man.tool, $man.case, $man.disc)
    Write-Log ("computer: {0} · user: {1} · PowerShell {2}" -f $env:COMPUTERNAME, $env:USERNAME, $PSVersionTable.PSVersion)
    $required = 0L
    foreach ($s in $man.sources) { $required += [long]$s.size }
    $targetDir = Select-Target $required
    if (-not $targetDir) { Write-Log "No target folder selected; nothing was done."; exit 4 }
    Start-Log (Join-Path $targetDir "restore_log.txt")
    Write-Log "target: $targetDir"
    foreach ($src in $man.sources) {
        $r = Restore-Source $src $targetDir
        if ($r -ne 0) { $result = $r; break }
    }
} catch {
    $result = 5
    Write-Log ("ERROR: {0}" -f $_.Exception.Message)
    Write-Log "If the disc cannot be read it may be scratched or damaged: read and repair the image with dvdisaster (see README.txt)."
}
if ($result -eq 0) { Write-Log "DONE. Files: $targetDir" }
exit $result
'''

RESTORE_CMD = r'''@echo off
chcp 65001 >nul
title bdpack - restore
echo.
echo   Restoring the file(s) on disc(s) written by bdpack.
echo   You can run this directly from the disc: you will be asked for a
echo   target folder, and told which disc to insert when another is needed.
echo.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore.ps1" %*
set RC=%errorlevel%
echo.
if "%RC%"=="0" (echo   Finished successfully.) else (echo   Not completed. Exit code: %RC%)
if not "%RC%"=="0" if not "%RC%"=="3" echo   If PowerShell does not work here, try MANUAL-JOIN.cmd.
pause
exit /b %RC%
'''

# PowerShell-free path: only tar.exe (Windows 10 1803+) and certutil. The
# per-source lines are generated from the manifest. Messages are ASCII (cmd code page).
MANUAL_HEAD = r'''@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title bdpack - manual join (no PowerShell needed)
rem Usage: MANUAL-JOIN.cmd [target folder] [/unattended] [search folders...]
set "KIT=%~dp0"
set "TAR=%SystemRoot%\System32\tar.exe"
set "CU=%SystemRoot%\System32\certutil.exe"
if not exist "%TAR%" (
  echo tar.exe not found. Windows 10 version 1803 or later is required.
  echo Open the parts in Explorer and use the copy /b method in README.txt.
  pause & exit /b 6
)
set "TARGET=%~1"
set "UNATT=0"
set "SEARCH="
shift
:argloop
if "%~1"=="" goto argdone
if /i "%~1"=="/unattended" (set "UNATT=1") else (set SEARCH=!SEARCH! "%~1")
shift
goto argloop
:argdone
if "%TARGET%"=="" if "%UNATT%"=="0" set /p "TARGET=Folder to write the files to (e.g. C:\restore): "
if "%TARGET%"=="" (echo No target folder given. & exit /b 4)
if not exist "%TARGET%\" mkdir "%TARGET%" 2>nul
if not exist "%TARGET%\" (echo Could not create folder: %TARGET% & exit /b 4)
echo Target: %TARGET%
'''

MANUAL_TAIL = r'''
echo.
echo DONE. Files: %TARGET%
if "%UNATT%"=="0" pause
exit /b 0

:part
rem %1 part file name, %2 disc number
rem Called from a block whose output is redirected to the joined file:
rem stdout = ONLY the part data (tar -xOf). All messages go to stderr (>&2).
rem Why no ">>": when cmd opens a file with ">>" it drops the last byte if it
rem is 0x1A (seen 28.11.2026: 1 byte lost on real data); "copy /b A+B A"
rem rereads the whole file for every part (hours at 56 GB). A single
rem "( ... ) > file" open avoids both.
set "P="
:search
for %%D in (!SEARCH!) do if not defined P if exist "%%~D\%~1" set "P=%%~D\%~1"
if not defined P if exist "%KIT%%~1" set "P=%KIT%%~1"
if not defined P for %%L in (C D E F G H I J K L M N O P Q R S T U V W X Y Z) do if not defined P if exist "%%L:\%~1" set "P=%%L:\%~1"
if not defined P (
  >&2 echo Part not found: %~1  ^(disc %~2^)
  if "%UNATT%"=="1" exit /b 3
  >&2 echo Insert disc %~2 and press any key. Close this window to quit.
  pause >nul
  goto search
)
>&2 echo   %~1  ^<-  !P!
"%TAR%" -xOf "!P!"
if errorlevel 1 (>&2 echo   ERROR: could not extract %~1 ^(disc %~2 may be damaged^) & exit /b 2)
exit /b 0

:size
rem %1 file, %2 expected bytes (compared as strings; no 32-bit limit)
for %%A in ("%~1") do set "SZ=%%~zA"
if not "!SZ!"=="%~2" (echo ERROR: Size mismatch: !SZ! bytes, expected %~2 & exit /b 2)
exit /b 0

:verify
rem %1 intermediate file, %2 expected digest, %3 final name, %4 algorithm (SHA1 / SHA256)
echo Computing %~4 (takes a while for large files)...
set "H="
for /f "skip=1 delims=" %%h in ('""%CU%" -hashfile "%~1" %~4"') do if not defined H set "H=%%h"
set "H=!H: =!"
if /i not "!H!"=="%~2" (
  echo ERROR: %~4 MISMATCH. Expected %~2 found !H!
  echo    The file was not given the evidence file name: %~1
  exit /b 2
)
if exist "%TARGET%\%~3" (echo ERROR: A file with the same name exists in the target; the verified file was kept as %~1 & exit /b 2)
ren "%~1" "%~3"
echo %~4 OK: !H!
exit /b 0
'''


def _cmd_lit(s: str) -> str:
    """Literal for a batch file: % is escaped, ! and " are rejected."""
    if "!" in s or '"' in s:
        raise ValueError(f"unsupported character for {MANUAL_JOIN_NAME}: {s!r}")
    return s.replace("%", "%%")


# Disc manifest: Turkish keys of the internal record → English (unknown keys are kept as is)
MANIFEST_KEYS_EN = {
    "surum": "format_version", "arac": "tool", "dava": "case", "disk": "disc",
    "disk_sayisi": "disc_count", "olusturma_utc": "created_utc", "bicim": "format",
    "kaynaklar": "sources", "parcalar": "parts", "ad": "name", "bayt": "size",
    "baslangic": "offset", "uzunluk": "length",
    "ham_sha1": "raw_sha1", "ham_sha256": "raw_sha256",
}


def manifest_en(obj):
    """Return a copy of the manifest with English keys; leaves English keys unchanged."""
    if isinstance(obj, dict):
        return {MANIFEST_KEYS_EN.get(k, k): manifest_en(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [manifest_en(v) for v in obj]
    return obj


def _digest(d: dict, prefix: str = "") -> tuple[str | None, str | None]:
    """(algorithm, value): sha1 first (v5+), otherwise the older sha256."""
    for alg in ("sha1", "sha256"):
        if d.get(prefix + alg):
            return alg, str(d[prefix + alg]).lower()
    return None, None


def manual_join_cmd(manifest: dict) -> str:
    manifest = manifest_en(manifest)
    lines = [MANUAL_HEAD]
    for src in manifest["sources"]:
        name = _cmd_lit(src["name"])
        lines.append(f'echo.\necho == {name}  ({src["size"]} bytes, {len(src["parts"])} parts)')
        lines.append(f'set "OUT=%TARGET%\\{name}{PARTIAL_SUFFIX}"')
        lines.append('if exist "%OUT%" del /f /q "%OUT%"')
        lines.append('set "RC="')
        # The joined file is opened ONCE; all parts are written to the same handle.
        lines.append('(')
        for p in src["parts"]:
            lines.append(f'if not defined RC call :part "{_cmd_lit(p["name"])}" {p["disc"]} '
                         f'|| set "RC=!errorlevel!"')
        lines.append(') > "%OUT%"')
        lines.append('if defined RC (del /f /q "%OUT%" & (if "%UNATT%"=="0" pause) & exit /b !RC!)')
        alg, val = _digest(src)
        if val:
            lines.append(f'call :verify "%OUT%" {val} "{name}" {alg.upper()} || '
                         f'(set "RC=!errorlevel!" & (if "%UNATT%"=="0" pause) & exit /b !RC!)')
        else:
            # No digest recorded (verification was off during compression): tar
            # checked the ZIP CRC32; the size is checked and the file renamed
            lines.append(f'call :size "%OUT%" {src["size"]} || '
                         f'(set "RC=!errorlevel!" & (if "%UNATT%"=="0" pause) & exit /b !RC!)')
            lines.append(f'if exist "%TARGET%\\{name}" (echo ERROR: A file with the same name '
                         f'exists in the target; the joined file was kept as %OUT% & exit /b 2)')
            lines.append(f'ren "%OUT%" "{name}"')
            lines.append('echo done: size OK - no digest recorded; ZIP CRC32 checked by tar')
    lines.append(MANUAL_TAIL)
    return "\n".join(lines)




README = '''bdpack - RESTORE INSTRUCTIONS
=============================

These discs hold the original evidence file(s) split into consecutive parts.
Each part is a standard ZIP file (Deflate) holding one byte range of the
original file. The parts are numbered in order: 0001-chunk01.zip,
0002-chunk02.zip ... The file inside each ZIP carries the order as well:
<file name>.part0001, <file name>.part0002 ...

No software needs to be installed; the tools built into Windows are enough.

1) EASIEST - RESTORE.cmd (double-click)
---------------------------------------
1. Insert disc 1 and double-click RESTORE.cmd on it.
2. The disc is read-only, so you are asked for a folder to write the files
   to. It needs as much free space as the original file(s).
3. When a part on another disc is needed it says "Insert disc N"; change
   the disc and press Enter.
4. Every part and the whole file are verified with SHA-1; at the end it
   prints "SHA-1 OK". A file gets its original name only after it has
   been verified (an incomplete or damaged file keeps the ".partial"
   extension).
5. A record of the run is written to restore_log.txt in the target folder.

Alternative: copy the contents of all discs into one folder and run
RESTORE.cmd there; then no disc changes are needed.

2) IF POWERSHELL DOES NOT WORK - MANUAL-JOIN.cmd
-----------------------------------------------
If PowerShell is restricted on the computer (e.g. by company policy),
double-click MANUAL-JOIN.cmd. It uses only the Windows tools tar.exe
(Windows 10 version 1803 and later) and certutil; it extracts the parts in
order, joins them and verifies the SHA-1.

3) FULLY MANUAL (Explorer + Command Prompt)
-------------------------------------------
1. Open each ZIP in Explorer and extract the .partNNNN file inside into
   one folder (right-click -> Extract All).
2. Join the parts in order in Command Prompt, for example:
   copy /b file.part0001+file.part0002+file.part0003 file
3. Compare the SHA-1 with the "sha1" value of the source in manifest.json:
   certutil -hashfile file SHA1

Linux/macOS: extract with unzip, then "cat file.part* > file" and
"sha1sum file".

IF A DISC CANNOT BE READ
------------------------
The discs carry RS03 error-correction data (dvdisaster) to rebuild
unreadable sectors. For a scratched or damaged disc, first read and repair
the image with dvdisaster, mount the repaired image in Windows
(right-click -> Mount) and then follow the steps above.

VERIFICATION
------------
manifest.json records, for each source file, its SHA-1 and size, and for
each part, the disc it is on, its byte range in the source and the SHA-1 of
its raw (uncompressed) content:

  tool, case, disc    bdpack version, case label, this disc ("1/2")
  sources             the original files
    name, size, sha1  file name, size in bytes, SHA-1 of the whole file
    parts             the parts of the file, in order
      name            ZIP file name on the disc
      size            size of the ZIP file in bytes
      disc            number of the disc holding the ZIP
      offset, length  byte range of the part in the original file
      raw_sha1        SHA-1 of the part's raw (uncompressed) content
      zip_sha1        SHA-1 of the ZIP file itself

Discs made by older bdpack versions use Turkish field names (kaynaklar,
parcalar, ad, bayt, ham_sha1 ...); RESTORE.cmd and MANUAL-JOIN.cmd read
both.
'''

README_VERIFIED = '''
During production the source was read twice and the SHA-1 digests of the two
reads matched part by part; every ZIP was opened and its content compared
with the source.
'''

README_UNVERIFIED = '''
WARNING: These discs were produced with verification switched off during
compression. manifest.json holds no digests; on restore only the size and
the ZIP CRC32 are checked.
'''


README_PARITY_SET = '''
IF A WHOLE DISC IS LOST
-----------------------
This set has @M@ parity disc(s) in addition to the @N@ data discs. Any @M@ of the
@T@ discs may be missing: the lost data disc(s) can be calculated from all the
others. Read the remaining discs, including the parity disc(s), with bdpack or
bdpack Rescue (Restore page) and choose "Rebuild missing disc"; or see
README.txt and rebuild.py on a parity disc.
'''

README_PARITY = '''bdpack - PARITY DISC @K@ OF @M@
===============================

This disc holds no evidence files. It holds parity data calculated from the
@N@ data discs of the set (case: @CASE@). It is needed only when a data disc is
lost or damaged beyond repair: any @M@ of the @T@ discs (data and parity) may be
missing.

If all @N@ data discs are readable, this disc is not needed: insert data disc 1
and run RESTORE.cmd there.

REBUILDING A LOST DISC
----------------------
You need: every other data disc of the set and as many parity discs as there
are lost data discs.

1) With bdpack or bdpack Rescue (Windows)
   Restore page: read the remaining data discs and the parity disc(s) into one
   image folder, then choose "Rebuild missing disc". The rebuilt image is
   accepted only when its SHA-1 equals the value recorded in manifest.json on
   this disc. After that the files are restored as usual.

2) Without bdpack - rebuild.py (any system with Python 3, no extra packages)
   a) Make an image file of every remaining data disc. If an image has
      unreadable sectors, repair it with dvdisaster first.
   b) Copy the contents of each parity disc to its own folder.
   c) Run, giving each image with its disc number, for example:
      python rebuild.py --out C:\\rebuilt --parity C:\\P1 1=disc1.iso 3=disc3.iso
   The result is an ISO image of the lost disc: mount it (right-click ->
   Mount) and run RESTORE.cmd.

HOW IT IS CALCULATED
--------------------
D(i) is the ISO file system area of data disc i: the first "iso_bytes" bytes of
the disc (the dvdisaster error-correction data after it is not included),
filled with zero bytes up to "length". P(k) is the content of all parity files
of parity disc k, one after the other. For every byte position:

   P(k) = c(k,1)*D(1) + c(k,2)*D(2) + ... + c(k,n)*D(n)

calculated in the field GF(2^8) with the polynomial 0x11D (addition is XOR).
c(k,i) are the "coefficients" in manifest.json, one row per parity disc. The
row of the first parity disc is all ones: its content is the plain XOR of the
data discs. The lost D(i) are found by solving these equations.

This is a Reed-Solomon erasure code with a Cauchy matrix. Published basis:
- I. S. Reed, G. Solomon, "Polynomial Codes Over Certain Finite Fields",
  J. SIAM 8(2), 300-304, 1960. doi:10.1137/0108018
- J. S. Plank, L. Xu, "Optimizing Cauchy Reed-Solomon Codes for Fault-Tolerant
  Network Storage Applications", IEEE NCA 2006, 173-180.
  doi:10.1109/nca.2006.43
- H. P. Anvin, "The mathematics of RAID-6" (same field and polynomial)

manifest.json, section "parity":
  index, count        this parity disc, number of parity discs
  polynomial          285 (0x11D)
  coefficients        one row per parity disc, one value per data disc
  length, sha1        size and SHA-1 of this disc's whole parity stream
  files               the parity files in order: name, size, SHA-1
  data_discs          per data disc: number, iso_bytes, SHA-1 of its ISO area
'''

REBUILD_PY = r'''#!/usr/bin/env python3
"""Rebuild lost data discs of a bdpack set from the remaining discs. Python 3 only.

python rebuild.py --out FOLDER --parity FOLDER [FOLDER ...] 1=disc1.iso 3=disc3.iso ...
  --parity  folder(s) with the contents of a parity disc (manifest.json, parity*.bin)
  N=IMAGE   image file of data disc N (repaired); give every data disc you still have
The calculation is described in README.txt.
"""
import argparse
import hashlib
import json
import os
import sys

EXP, LOG, x = [0] * 510, [0] * 256, 1
for i in range(255):
    EXP[i] = EXP[i + 255] = x
    LOG[x] = i
    x = (x << 1) ^ (0x11D if x & 0x80 else 0)


def mul(a, b):
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def inverse(a):
    n = len(a)
    w = [list(r) + [int(i == j) for j in range(n)] for i, r in enumerate(a)]
    for c in range(n):
        p = next(r for r in range(c, n) if w[r][c])
        w[c], w[p] = w[p], w[c]
        f = EXP[255 - LOG[w[c][c]]]
        w[c] = [mul(f, v) for v in w[c]]
        for r in range(n):
            if r != c and w[r][c]:
                g = w[r][c]
                w[r] = [v ^ mul(g, u) for v, u in zip(w[r], w[c])]
    return [r[n:] for r in w]


def blocks(files, length, size, want, name):
    """The first `length` bytes of the files in blocks, zero filled; checks the SHA-1."""
    h, left, todo = hashlib.sha1(), length, list(files)
    f = None
    while True:
        buf = b""
        while len(buf) < size and left:
            if f is None:
                if not todo:
                    sys.exit("%s: file too short" % name)
                f = open(todo.pop(0), "rb")
            d = f.read(min(size - len(buf), left))
            if not d:
                f.close()
                f = None
                continue
            buf += d
            left -= len(d)
        h.update(buf)
        if not left and h is not None and want:
            if h.hexdigest() != want.lower():
                sys.exit("%s: SHA-1 does not match the manifest - repair the image first" % name)
            want = None
        yield buf + bytes(size - len(buf))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--parity", nargs="+", required=True)
    ap.add_argument("images", nargs="*", metavar="N=IMAGE")
    a = ap.parse_args()
    # "--parity P1 1=a.iso": the images may have been taken for parity folders
    folders = [p for p in a.parity if os.path.isdir(p)]
    pairs = a.images + [p for p in a.parity if not os.path.isdir(p)]
    have = {int(n): path for n, path in (p.split("=", 1) for p in pairs)}
    par = {}
    for d in folders:
        with open(os.path.join(d, "manifest.json"), encoding="utf-8-sig") as f:
            p = json.load(f)["parity"]
        par[p["index"]] = (d, p)
    p0 = next(iter(par.values()))[1]
    if any(p["data_discs"] != p0["data_discs"] for _d, p in par.values()):
        sys.exit("the parity discs belong to different sets")
    table = {d["disc"]: d for d in p0["data_discs"]}
    coef, length = p0["coefficients"], p0["length"]
    known = sorted(i for i in table if i in have)
    lost = sorted(i for i in table if i not in have)
    if not lost:
        sys.exit("no data disc is missing")
    if len(lost) > len(par):
        sys.exit("%d data discs are missing, only %d parity disc(s) given" % (len(lost), len(par)))
    use = sorted(par)[:len(lost)]
    inv = inverse([[coef[k - 1][i - 1] for i in lost] for k in use])
    rows = []
    for r in range(len(lost)):
        row = []
        for i in known:
            v = 0
            for q, k in enumerate(use):
                v ^= mul(inv[r][q], coef[k - 1][i - 1])
            row.append(v)
        rows.append(row + inv[r])
    size = 4 << 20
    src = [blocks([have[i]], table[i]["iso_bytes"], size, table[i]["sha1"], "disc %d" % i)
           for i in known]
    src += [blocks([os.path.join(par[k][0], f["name"]) for f in par[k][1]["files"]], length, size,
                   par[k][1]["sha1"], "parity disc %d" % k) for k in use]
    tabs = {c: bytes(mul(c, v) for v in range(256)) for r in rows for c in r}
    os.makedirs(a.out, exist_ok=True)
    names = [os.path.join(a.out, "disc%02d_rebuilt.iso" % i) for i in lost]
    out = [open(n + ".partial", "wb") for n in names]
    hs = [hashlib.sha1() for _n in names]
    for pos in range(0, length, size):
        data = [next(s) for s in src]
        for r, i in enumerate(lost):
            v = 0
            for c, d in zip(rows[r], data):
                if c:
                    v ^= int.from_bytes(d if c == 1 else d.translate(tabs[c]), "little")
            b = v.to_bytes(size, "little")[:max(0, table[i]["iso_bytes"] - pos)]
            out[r].write(b)
            hs[r].update(b)
        print("\r%5.1f %%" % (100.0 * min(length, pos + size) / length), end="", flush=True)
    print()
    bad = 0
    for r, i in enumerate(lost):
        out[r].close()
        if hs[r].hexdigest() == table[i]["sha1"].lower():
            os.replace(names[r] + ".partial", names[r])
            print("disc %d rebuilt, SHA-1 OK: %s" % (i, names[r]))
        else:
            bad = 1
            print("disc %d: SHA-1 MISMATCH, kept as %s.partial" % (i, names[r]))
    sys.exit(bad)


if __name__ == "__main__":
    main()
'''


def _fill(text: str, **kw) -> str:
    for k, v in kw.items():
        text = text.replace(f"@{k}@", str(v))
    return text


def _write(folder: Path, files: dict[str, tuple[str, str]]) -> list[Path]:
    paths: list[Path] = []
    for name, (content, enc) in files.items():
        p = folder / name
        # Windows line endings (CRLF): for cmd and Notepad
        p.write_bytes(content.replace("\r\n", "\n").replace("\n", "\r\n").encode(enc))
        paths.append(p)
    return paths


def write_parity_kit(folder: Path, manifest: dict) -> list[Path]:
    '''Manifest, instructions and rebuild script of a parity disc.'''
    folder.mkdir(parents=True, exist_ok=True)
    par, n = manifest["parity"], int(manifest["disc_count"])
    return _write(folder, {
        "manifest.json": (json.dumps(manifest, indent=2, ensure_ascii=False), "utf-8"),
        README_NAME: (_fill(README_PARITY, K=par["index"], M=par["count"], N=n,
                            T=n + par["count"], CASE=manifest.get("case", "")), "utf-8-sig"),
        REBUILD_NAME: (REBUILD_PY, "utf-8"),
    })


def write_kit(folder: Path, manifest: dict) -> list[Path]:
    """Write the restore kit for one disc; return the paths to add to the ISO."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in _OLD_KIT_FILES:             # leftover old (Turkish-named / Python) kit
        (folder / old).unlink(missing_ok=True)
    manifest = manifest_en(manifest)
    verified = all(_digest(s)[1] for s in manifest["sources"])
    m = int(manifest.get("parity_count") or 0)
    n = int(manifest.get("disc_count") or 1)
    return _write(folder, {
        "manifest.json": (json.dumps(manifest, indent=2, ensure_ascii=False), "utf-8"),
        # PowerShell 5.1 treats UTF-8 without BOM as ANSI → non-ASCII characters break
        RESTORE_PS1_NAME: (RESTORE_PS1, "utf-8-sig"),
        RESTORE_CMD_NAME: (RESTORE_CMD, "ascii"),
        # after chcp 65001 lines are read as UTF-8 (for non-ASCII letters in file names)
        MANUAL_JOIN_NAME: (manual_join_cmd(manifest), "utf-8"),
        README_NAME: (README + (_fill(README_PARITY_SET, M=m, N=n, T=n + m) if m else "")
                      + (README_VERIFIED if verified else README_UNVERIFIED), "utf-8-sig"),
    })
