# Đăng ký Windows Task Scheduler chạy doomsday_tracker.py mỗi N phút (chạy ẩn, không hiện cửa sổ).
#   .\dat_lich_tu_dong.ps1                         # mặc định mỗi 10 phút, mọi phòng premium
#   .\dat_lich_tu_dong.ps1 -Minutes 5 -TrackerArgs '--formats IMAX --city "Hồ Chí Minh"'
#   .\dat_lich_tu_dong.ps1 -Remove                 # gỡ lịch
param(
    [int]$Minutes = 10,
    [string]$TrackerArgs = "",
    [switch]$Remove
)
$TaskName = "DoomsdayCGVTracker"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Đã gỡ lịch $TaskName."
    return
}

$script = Join-Path $PSScriptRoot "doomsday_tracker.py"
$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python.exe -ErrorAction Stop).Source }

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`" $TrackerArgs" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $Minutes) -RepetitionDuration (New-TimeSpan -Days 30)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Theo dõi suất IMAX/premium Avengers: Doomsday tại CGV" -Force | Out-Null
Write-Host "Đã đặt lịch: chạy mỗi $Minutes phút trong 30 ngày (task '$TaskName')."
Write-Host "Kết quả mới nhất nằm trong doomsday_showtimes.md cạnh script."
