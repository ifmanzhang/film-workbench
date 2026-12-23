# 在桌面创建 Film 快捷方式（指向 Film.vbs，双击无黑窗启动）
$desktop = [Environment]::GetFolderPath("Desktop")
$target  = Join-Path $PSScriptRoot "Film.vbs"
$icon    = Join-Path $PSScriptRoot "assets\icons\app.ico"
$link    = Join-Path $desktop "Film.lnk"

$shell = New-Object -ComObject WScript.Shell
$sc    = $shell.CreateShortcut($link)
$sc.TargetPath       = "wscript.exe"
$sc.Arguments        = "`"$target`""
$sc.WorkingDirectory = $PSScriptRoot
$sc.Description      = "Film — 影视文件处理工作台"
if (Test-Path $icon) { $sc.IconLocation = $icon }
$sc.Save()

Write-Host "快捷方式已创建：$link"
