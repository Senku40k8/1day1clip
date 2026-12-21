<#
.SYNOPSIS
  Crée (ou supprime) la tâche planifiée Windows qui lance 1day1clip.

.DESCRIPTION
  - Lancement toutes les heures, à l'heure pile. Les heures de publication sont
    décidées par le script dans le fuseau de config.json (13h00 -> 23h00, heure
    de Paris par défaut), quel que soit le fuseau du PC et même quand l'heure
    d'été ne change pas à la même date. Hors fenêtre, si le clip du jour est
    déjà publié ou si Valorant tourne, le script sort en moins d'une seconde.
  - Lancé avec pythonw.exe (aucune fenêtre de console).
  - Si le PC était éteint, la tâche démarre dès qu'il est allumé.
  - Une seule instance à la fois.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Remove
#>
param(
    [string]$TaskName = "1day1clip",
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

# Tous les jours à 00:00 (heure du PC), répété toutes les heures pendant 24 h.
$Trigger = New-ScheduledTaskTrigger -Daily -At "00:00"
$Repeat = New-ScheduledTaskTrigger -Once -At "00:00" `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 24)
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
    -Principal $Principal -Description "1 day 1 clip : publie un clip Valorant Medal sur TikTok (13h00 -> 23h00, heure de Paris)" -Force | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
Write-Host "Tâche '$TaskName' créée : un essai toutes les heures (publication de 13h00 à 23h00, heure de Paris)."
Write-Host "Python : $Pythonw"
Write-Host "Prochaine exécution : $($info.NextRunTime)"
