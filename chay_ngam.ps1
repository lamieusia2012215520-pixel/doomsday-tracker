# Cho rap_tracker.py tự chạy ngầm mỗi khi đăng nhập Windows (và chạy luôn bây giờ).
#   .\chay_ngam.ps1           # bật
#   .\chay_ngam.ps1 -Remove   # tắt hẳn
param([switch]$Remove)
$TaskName = "DoomsdayRapTracker"
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -like "*rap_tracker.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
if ($Remove) { Write-Host "Đã tắt tracker."; return }

$script = Join-Path $PSScriptRoot "rap_tracker.py"
$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python.exe -ErrorAction Stop).Source }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`"" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Theo dõi Doomsday: CGV Vạn Hạnh + Galaxy Sala, push iPhone" -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Đã bật: tracker đang chạy ngầm và sẽ tự chạy lại mỗi lần đăng nhập."
Write-Host "Nhật ký: rap_tracker.log"
