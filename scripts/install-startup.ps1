$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$venvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $venvPython) {
    $python = $venvPython
} else {
    $python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
& $python -c 'import uvicorn, fastapi, alembic'
if ($LASTEXITCODE -ne 0) {
    throw 'Install the NetScope dependencies before registering startup.'
}
$pythonWindowless = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonWindowless)) {
    throw 'pythonw.exe was not found next to the selected Python interpreter.'
}

$taskName = 'NetScope'
$description = 'Starts and supervises the local NetScope panel on 127.0.0.1:8000.'
$existing = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and $existing.Description -ne $description) {
    throw 'A different scheduled task already uses the NetScope name.'
}

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$scriptFile = Join-Path $PSScriptRoot 'supervise.py'
$action = New-ScheduledTaskAction -Execute $pythonWindowless -Argument ('"' + $scriptFile + '"') -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $taskName -TaskPath '\' -Description $description -Action $action `
    -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $taskName -TaskPath '\'
Get-ScheduledTask -TaskName $taskName -TaskPath '\' | Select-Object TaskName, State
