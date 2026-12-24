<#
.SYNOPSIS
  Crée (ou supprime) les tâches planifiées Windows de 1day1clip.

.DESCRIPTION
  Tâche « 1day1clip » :
  - lancement toutes les heures, à l'heure pile. Les heures de publication sont
    décidées par le script dans le fuseau de config.json (13h00 -> 23h00, heure
    de Paris par défaut), quel que soit le fuseau du PC. Hors fenêtre, si tout
    est déjà publié ou si Valorant tourne, le script sort en moins d'une seconde ;
  - si le PC était éteint, la tâche démarre dès qu'il est allumé ;
  - lancée avec pythonw.exe (aucune fenêtre de console), une seule instance à la fois.

  Tâche « 1day1clip-reveil » : SORT LE PC DE LA VEILLE pour publier à l'heure.
  - 13h01 heure de Paris (7h01 au Québec ; 8h01 les quelques semaines où l'heure
    d'été ne change pas à la même date des deux côtés de l'Atlantique) ;
  - 15h45 heure de Paris quand YouTube/Instagram/Facebook sont activés : 2e vidéo
    du rattrapage (2 par jour), même si personne n'utilise le PC.
  - Les heures exactes sont calculées par le script (python -m clipbot.power
    --wake-plan) pour les ~4 prochaines années : relance ce fichier d'ici là, ou
    après avoir modifié start_hour / timezone / platforms dans config.json.
  - Le réveil ne marche que si le PC est EN VEILLE (pas éteint) et BRANCHÉ sur
    secteur : Windows désactive par défaut les minuteurs de réveil sur batterie.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -NoWake
  powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Remove
#>
param(
    [string]$TaskName = "1day1clip",
    [switch]$NoWake,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WakeTaskName = "$TaskName-reveil"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $WakeTaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Tâches '$TaskName' et '$WakeTaskName' supprimées."
    return
}

# Python : venv du projet en priorité, sinon pythonw du PATH.
$Pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "pythonw.exe introuvable : crée d'abord le venv (voir README)." }
    $Pythonw = $cmd.Source
}
$Python = Join-Path (Split-Path -Parent $Pythonw) "python.exe"
$MainPy = Join-Path $ProjectDir "main.py"

$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$MainPy`"" -WorkingDirectory $ProjectDir

# Session interactive de l'utilisateur courant (nécessaire pour le navigateur et les notifications).
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

# --- Tâche horaire --------------------------------------------------------------------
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

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Principal $Principal -Description "1 day 1 clip : publie un clip Valorant Medal par jour (13h00 -> 23h00, heure de Paris)" -Force | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
Write-Host "Tâche '$TaskName' créée : un essai toutes les heures (publication de 13h00 à 23h00, heure de Paris)."
Write-Host "Python : $Pythonw"
Write-Host "Prochaine exécution : $($info.NextRunTime)"

# --- Tâche de réveil -------------------------------------------------------------------
if ($NoWake) {
    Unregister-ScheduledTask -TaskName $WakeTaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Réveil du PC désactivé (-NoWake)."
    return
}
if (-not (Test-Path $Python)) { throw "python.exe introuvable à côté de $Pythonw." }
Push-Location $ProjectDir
try {
    $Plan = & $Python -m clipbot.power --wake-plan
    if ($LASTEXITCODE -ne 0) { throw "calcul des heures de réveil impossible (config.json valide ?)" }
} finally {
    Pop-Location
}
$WakeTriggers = @()
foreach ($line in @($Plan)) {
    if (-not $line) { continue }
    $start, $end = $line.Trim() -split '\|'
    $t = New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($start, "yyyy-MM-ddTHH:mm:ss", $null))
    $t.EndBoundary = $end
    $WakeTriggers += $t
}
if ($WakeTriggers.Count -eq 0) { throw "aucune heure de réveil calculée." }

# Pas de -StartWhenAvailable : un réveil manqué est rattrapé par la tâche horaire.
$WakeSettings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 50) `
    -Priority 7

Register-ScheduledTask -TaskName $WakeTaskName -Action $Action -Trigger $WakeTriggers -Settings $WakeSettings `
    -Principal $Principal -Description "1 day 1 clip : sort le PC de la veille pour publier (13h01 et, pendant le rattrapage, 15h45, heure de Paris)" -Force | Out-Null

$wakeInfo = Get-ScheduledTask -TaskName $WakeTaskName | Get-ScheduledTaskInfo
$hours = ($Plan | ForEach-Object { ($_ -split '\|')[0].Substring(11, 5) } | Sort-Object -Unique) -join ", "
Write-Host "Tâche '$WakeTaskName' créée : réveil du PC à $hours (heure du PC, selon la date)."
Write-Host "Prochain réveil : $($wakeInfo.NextRunTime)"

# Minuteurs de réveil autorisés sur secteur ? (Options d'alimentation > Veille > Autoriser les minuteurs de réveil)
$rtc = powercfg /q SCHEME_CURRENT SUB_SLEEP RTCWAKE 2>$null | Select-String "0x0000000" | Select-Object -First 1
if ($rtc -and $rtc.ToString() -match "0x00000000$") {
    Write-Warning "Les minuteurs de réveil sont désactivés sur secteur : active 'Autoriser les minuteurs de réveil' dans les options d'alimentation."
} else {
    Write-Host "Le PC doit rester en veille (pas éteint) et branché sur secteur pour être réveillé."
}
