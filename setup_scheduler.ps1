<#
.SYNOPSIS
  Crée (ou supprime) la tâche planifiée Windows qui lance 1day1clip.

.DESCRIPTION
  - Déclenchement quotidien à 12h00 (start_hour), puis toutes les heures pendant 13 h
    (12h00 -> 01h00). Le script sort immédiatement si le clip du jour est déjà publié,
    si Valorant tourne, ou s'il est hors fenêtre.
  - Lancé avec pythonw.exe (aucune fenêtre de console).
  - Si le PC était éteint à 12h00, la tâche démarre dès qu'il est allumé.
  - Une seule instance à la fois.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -StartTime 12:00 -RepeatHours 13
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Remove
#>
param(
    [string]$TaskName = "1day1clip",
    [string]$StartTime = "12:00",
    [int]$RepeatHours = 13,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Tâche '$TaskName' supprimée."
    return
}

# Python : venv du projet en priorité, sinon pythonw du PATH.
$Pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "pythonw.exe introuvable : crée d'abord le venv (voir README)." }
    $Pythonw = $cmd.Source
}
$MainPy = Join-Path $ProjectDir "main.py"

$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$MainPy`"" -WorkingDirectory $ProjectDir

# Quotidien à 12h00, répété toutes les heures pendant 13 h.
$Trigger = New-ScheduledTaskTrigger -Daily -At $StartTime
$Repeat = New-ScheduledTaskTrigger -Once -At $StartTime `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours $RepeatHours)
$Trigger.Repetition = $Repeat.Repetition

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 50) `
    -Priority 7

# Session interactive de l'utilisateur courant (nécessaire pour le navigateur).
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Principal $Principal -Description "1 day 1 clip : publie un clip Valorant Medal sur TikTok (12h00 -> 01h00)" -Force | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
Write-Host "Tâche '$TaskName' créée : tous les jours à $StartTime, puis toutes les heures pendant $RepeatHours h."
Write-Host "Python : $Pythonw"
Write-Host "Prochaine exécution : $($info.NextRunTime)"
