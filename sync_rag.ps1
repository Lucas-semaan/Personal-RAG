#Requires -Version 5.1
<#
.SYNOPSIS
    Synchronisation sens unique (SharePoint/OneDrive -> Bibliotheque locale sans photos)
    puis indexation incrementale dans Qdrant local CPU pour le RAG Local IFPC.
.NOTES
    Lit dynamiquement Sources.txt (supporte les exclusions `sauf "..."`).
    Ne modifie JAMAIS les dossiers sources SharePoint.
#>

param(
    [switch]$SkipMirror,
    [switch]$SkipOutlook,
    [switch]$SkipIndex,
    [switch]$ForceReindex
)

$ErrorActionPreference = 'Stop'

$BaseDir     = $PSScriptRoot
$SourcesFile = Join-Path $BaseDir 'Sources.txt'
$MirrorDir   = Join-Path $BaseDir 'Bibliotheque'
$MailsDir    = Join-Path $BaseDir 'Mails'
$LogFile     = Join-Path $BaseDir 'sync_rag.log'
$LockFile    = Join-Path $BaseDir '.sync_rag.lock'
$PythonExe   = Join-Path $BaseDir '.venv\Scripts\python.exe'

# Formats documentaires autorises (AUCUNE photo / image / video)
$AllowedPatterns = @('*.docx', '*.pptx', '*.pdf', '*.xlsx', '*.xls', '*.csv', '*.eml', '*.msg')

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $line = "[$ts] $Message"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Read-SourcesUtf8OrAnsi {
    param([string]$Path)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $utf8Text = [System.Text.Encoding]::UTF8.GetString($bytes)
    if ($utf8Text.Contains([char]0xFFFD)) {
        return [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::Default)
    }
    return ($utf8Text -split "`r?`n")
}

function Parse-SourceLine {
    param([string]$Line)
    $trimmed = $Line.Trim()
    if (-not $trimmed -or $trimmed.StartsWith('#')) { return $null }

    # Decoupe sur le mot-cle "sauf" (insensible a la casse)
    $parts = [regex]::Split($trimmed, '\s+sauf\s+', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    $srcPath = $parts[0].Trim().Trim('"').Trim("'")
    if (-not $srcPath) { return $null }

    $excludes = @()
    for ($i = 1; $i -lt $parts.Length; $i++) {
        $ex = $parts[$i].Trim().Trim('"').Trim("'")
        if ($ex) { $excludes += $ex }
    }

    return [PSCustomObject]@{
        Source   = $srcPath
        Excludes = $excludes
    }
}

# Protection contre les lancements simultanes
if (Test-Path -LiteralPath $LockFile) {
    $lockInfo = Get-Item -LiteralPath $LockFile
    $ageMinutes = ((Get-Date) - $lockInfo.LastWriteTime).TotalMinutes
    if ($ageMinutes -lt 120) {
        Write-Host "Une synchronisation est deja en cours (lock vieux de $([math]::Round($ageMinutes,1)) min). Abandon."
        exit 0
    }
    Remove-Item -LiteralPath $LockFile -Force -ErrorAction SilentlyContinue
}

New-Item -ItemType Directory -Path $MirrorDir -Force | Out-Null
New-Item -ItemType Directory -Path $MailsDir  -Force | Out-Null
Set-Content -LiteralPath $LockFile -Value "PID=$PID Started=$(Get-Date -Format o)" -Encoding UTF8

try {
    Write-Log "=== Debut synchronisation RAG IFPC LUCAS ==="

    if (-not $SkipMirror) {
        if (-not (Test-Path -LiteralPath $SourcesFile)) {
            throw "Fichier Sources.txt introuvable : $SourcesFile"
        }

        $rawLines = Read-SourcesUtf8OrAnsi -Path $SourcesFile
        $entries = @()
        foreach ($line in $rawLines) {
            $parsed = Parse-SourceLine -Line $line
            if ($null -ne $parsed) { $entries += $parsed }
        }

        $expectedDestNames = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

        foreach ($entry in $entries) {
            $src = $entry.Source
            if (-not (Test-Path -LiteralPath $src)) {
                Write-Log "ATTENTION : Dossier source introuvable (ignore) : $src"
                continue
            }

            $leafName = Split-Path -Path $src -Leaf
            # En cas de doublon de nom de dossier final, ajoute le nom du parent
            if ($expectedDestNames.Contains($leafName)) {
                $parentName = Split-Path -Path (Split-Path -Path $src -Parent) -Leaf
                $leafName = "${parentName}__${leafName}"
            }
            [void]$expectedDestNames.Add($leafName)

            $dst = Join-Path $MirrorDir $leafName
            New-Item -ItemType Directory -Path $dst -Force | Out-Null

            # Arguments robocopy : sens unique, sans dossiers vides, purge des fichiers supprimes, ZERO photo
            $roboArgs = @(
                $src,
                $dst
            ) + $AllowedPatterns + @(
                '/S', '/PURGE',
                '/XF', '~$*',
                '/R:2', '/W:3', '/MT:4',
                '/NP', '/NFL', '/NDL', '/NJH', '/NJS'
            )

            if ($entry.Excludes.Count -gt 0) {
                $roboArgs += '/XD'
                $roboArgs += $entry.Excludes
            }

            Write-Log "Miroir sens unique : $leafName (exclusions: $($entry.Excludes.Count))"
            & robocopy.exe @roboArgs | Out-Null
            $rc = $LASTEXITCODE
            if ($rc -ge 8) {
                Write-Log "ERREUR robocopy (code $rc) sur : $src"
            } else {
                Write-Log "OK ($leafName, code robocopy=$rc)"
            }
        }

        # Nettoyage des dossiers racines retires de Sources.txt (preserve _Imports_Manuels si present)
        Get-ChildItem -LiteralPath $MirrorDir -Directory | ForEach-Object {
            if ($_.Name -eq '_Imports_Manuels') { return }
            if (-not $expectedDestNames.Contains($_.Name)) {
                Write-Log "Suppression du dossier retire de Sources.txt : $($_.Name)"
                Remove-Item -LiteralPath $_.FullName -Recurse -Force
            }
        }
    }

    if (-not $SkipOutlook) {
        if (Test-Path -LiteralPath $PythonExe) {
            Write-Log "Synchronisation lecture seule des mails Outlook Classique -> Mails/outlook..."
            $outlookOutput = & $PythonExe -m local_doc_rag.outlook_sync 2>&1
            $outlookExit = $LASTEXITCODE
            foreach ($ol in $outlookOutput) {
                Add-Content -LiteralPath $LogFile -Value ("  " + $ol.ToString()) -Encoding UTF8
            }
            if ($outlookExit -ne 0) {
                Write-Log "ATTENTION : Synchronisation Outlook ignoree (code $outlookExit - verifier qu'Outlook Classique est ouvert)."
            } else {
                Write-Log "Synchronisation Outlook terminee avec succes."
            }
        }
    }

    if (-not $SkipIndex) {
        if (-not (Test-Path -LiteralPath $PythonExe)) {
            throw "Python venv introuvable : $PythonExe"
        }
        Write-Log "Lancement de l'indexation incrementale Qdrant CPU..."
        $env:HF_HUB_DISABLE_XET = '1'
        $env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'
        $pyArgs = @('-m', 'local_doc_rag.indexer')
        if ($ForceReindex) { $pyArgs += '--force' }

        $indexOutput = & $PythonExe @pyArgs 2>&1
        $pyExit = $LASTEXITCODE
        foreach ($ol in $indexOutput) {
            Add-Content -LiteralPath $LogFile -Value ("  " + $ol.ToString()) -Encoding UTF8
        }
        if ($pyExit -ne 0) {
            throw "Echec de l'indexation Qdrant (code $pyExit). Voir $LogFile"
        }
        Write-Log "Indexation Qdrant terminee avec succes."
    }

    Write-Log "=== Fin synchronisation RAG IFPC LUCAS ==="
}
finally {
    Remove-Item -LiteralPath $LockFile -Force -ErrorAction SilentlyContinue
}
