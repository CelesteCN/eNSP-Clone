param(
    [string]$StateFile = "",
    [switch]$Silent
)

$ErrorActionPreference = "Stop"

function Read-State([string]$path) {
    $state = @{}
    if ($path -and (Test-Path -LiteralPath $path)) {
        foreach ($line in [System.IO.File]::ReadAllLines($path, [System.Text.Encoding]::UTF8)) {
            $idx = $line.IndexOf('=')
            if ($idx -gt 0) {
                $state[$line.Substring(0, $idx).Trim()] = $line.Substring($idx + 1).Trim()
            }
        }
    }
    return $state
}

$state = Read-State $StateFile
$defaultRoot = if (Test-Path -LiteralPath 'D:\') { 'D:\ensp' } else { Join-Path $env:LOCALAPPDATA 'eNSP-Clone' }
$installDir = if ($state.ContainsKey('install_dir')) { $state['install_dir'] } else { $defaultRoot }
$distro = if ($state.ContainsKey('distro')) { $state['distro'] } else { 'ensp-clone' }
$userData = if ($state.ContainsKey('user_data_dir')) { $state['user_data_dir'] } else { $defaultRoot }
$uninstaller = if ($state.ContainsKey('uninstaller_exe')) { $state['uninstaller_exe'] } else { Join-Path $installDir 'app\eNSP-Clone-Uninstall.exe' }
$logDir = Join-Path $userData 'logs'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupDefault = Join-Path $userData ("backup-" + $stamp)

function Invoke-Uninstall([string]$backupDir, [bool]$deleteData, [bool]$restoreCfg) {
    if (-not (Test-Path -LiteralPath $uninstaller)) {
        throw "找不到卸载程序：$uninstaller"
    }
    $argsList = @('--uninstall', '--yes', "--state-file=$StateFile")
    if ($backupDir) { $argsList += "--backup-dir=$backupDir" }
    if ($deleteData) { $argsList += '--delete-user-data' }
    if ($restoreCfg) { $argsList += '--restore-wslconfig' } else { $argsList += '--no-restore-wslconfig' }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $uninstaller
    $psi.Arguments = ($argsList | ForEach-Object {
        if ($_ -match '\s') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    [void]$p.Start()
    $out = $p.StandardOutput.ReadToEnd()
    $err = $p.StandardError.ReadToEnd()
    $p.WaitForExit()
    return @{ code = $p.ExitCode; output = ($out + "`n" + $err).Trim() }
}

if ($Silent) {
    $r = Invoke-Uninstall "" $false $true
    Write-Output $r.output
    try { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue } catch { }
    try { $d = Split-Path -Parent $PSCommandPath; if ((Get-ChildItem -LiteralPath $d -Force -ErrorAction SilentlyContinue | Measure-Object).Count -eq 0) { Remove-Item -LiteralPath $d -Force -ErrorAction SilentlyContinue } } catch { }
    exit $r.code
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = "eNSP 克隆 卸载"
$form.Size = New-Object System.Drawing.Size(680, 620)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.MinimizeBox = $false

$title = New-Object System.Windows.Forms.Label
$title.Text = "卸载 eNSP 克隆"
$title.Font = New-Object System.Drawing.Font("Microsoft YaHei UI", 14, [System.Drawing.FontStyle]::Bold)
$title.Location = New-Object System.Drawing.Point(20, 16)
$title.Size = New-Object System.Drawing.Size(620, 32)
$form.Controls.Add($title)

$desc = New-Object System.Windows.Forms.Label
$desc.Text = "卸载前请确认下方删除与保留清单。默认不会删除你的拓扑、抓包和导出镜像。"
$desc.Location = New-Object System.Drawing.Point(20, 52)
$desc.Size = New-Object System.Drawing.Size(620, 24)
$form.Controls.Add($desc)

$delGroup = New-Object System.Windows.Forms.GroupBox
$delGroup.Text = "将删除"
$delGroup.Location = New-Object System.Drawing.Point(20, 84)
$delGroup.Size = New-Object System.Drawing.Size(620, 132)
$form.Controls.Add($delGroup)
$delText = New-Object System.Windows.Forms.Label
$delText.Text = ("• 专用 WSL2 发行版 " + $distro + " 及其 VHDX（后端数据、Docker 镜像和容器状态）`r`n" +
    "• 程序目录 " + (Join-Path $installDir 'app') + " 中的 eNSP-Clone.exe 和卸载器`r`n" +
    "• 桌面与开始菜单中的 eNSP 克隆快捷方式`r`n" +
    "• 安装日志、临时安装状态/内核文件（被占用时保留并提示）`r`n" +
    "• 仅当 .wslconfig 仍是安装写入值且备份存在时，恢复安装前配置")
$delText.Location = New-Object System.Drawing.Point(12, 22)
$delText.Size = New-Object System.Drawing.Size(596, 100)
$delGroup.Controls.Add($delText)

$keepGroup = New-Object System.Windows.Forms.GroupBox
$keepGroup.Text = "默认保留（不删除）"
$keepGroup.Location = New-Object System.Drawing.Point(20, 224)
$keepGroup.Size = New-Object System.Drawing.Size(620, 80)
$form.Controls.Add($keepGroup)
$keepText = New-Object System.Windows.Forms.Label
$keepText.Text = ("用户拓扑与实验 " + (Join-Path $userData 'labs') + "、抓包 " + (Join-Path $userData 'captures') + "、`r`n" +
    "导出/镜像目录 " + (Join-Path $userData 'export') + "、设置 " + (Join-Path $userData 'settings.json') + "、日志目录。")
$keepText.Location = New-Object System.Drawing.Point(12, 22)
$keepText.Size = New-Object System.Drawing.Size(596, 50)
$keepGroup.Controls.Add($keepText)

$backupChk = New-Object System.Windows.Forms.CheckBox
$backupChk.Text = "卸载前备份拓扑与用户数据到："
$backupChk.Checked = $true
$backupChk.Location = New-Object System.Drawing.Point(20, 316)
$backupChk.Size = New-Object System.Drawing.Size(250, 24)
$form.Controls.Add($backupChk)
$backupBox = New-Object System.Windows.Forms.TextBox
$backupBox.Text = $backupDefault
$backupBox.Location = New-Object System.Drawing.Point(270, 316)
$backupBox.Size = New-Object System.Drawing.Size(290, 24)
$form.Controls.Add($backupBox)
$browseBtn = New-Object System.Windows.Forms.Button
$browseBtn.Text = "浏览..."
$browseBtn.Location = New-Object System.Drawing.Point(566, 315)
$browseBtn.Size = New-Object System.Drawing.Size(74, 26)
$browseBtn.Add_Click({
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = "选择用户数据备份目录"
    if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $backupBox.Text = $dlg.SelectedPath }
})
$form.Controls.Add($browseBtn)

$deleteChk = New-Object System.Windows.Forms.CheckBox
$deleteChk.Text = "同时删除用户拓扑、抓包与设置（不可恢复；export 目录始终保留）"
$deleteChk.ForeColor = [System.Drawing.Color]::Firebrick
$deleteChk.Location = New-Object System.Drawing.Point(20, 350)
$deleteChk.Size = New-Object System.Drawing.Size(620, 24)
$deleteChk.Add_Click({
    if ($deleteChk.Checked) {
        $answer = [System.Windows.Forms.MessageBox]::Show($form,
            "这会删除 labs、captures 与 settings.json，且无法恢复。确定要删除用户数据吗？",
            "确认删除用户数据", "YesNo", "Warning")
        if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) { $deleteChk.Checked = $false }
    }
})
$form.Controls.Add($deleteChk)

$restoreChk = New-Object System.Windows.Forms.CheckBox
$restoreChk.Text = "如果 .wslconfig 未被用户修改，则恢复安装前备份（不覆盖用户自定义配置）"
$restoreChk.Checked = $true
$restoreChk.Location = New-Object System.Drawing.Point(20, 380)
$restoreChk.Size = New-Object System.Drawing.Size(620, 24)
$form.Controls.Add($restoreChk)

$logBox = New-Object System.Windows.Forms.TextBox
$logBox.Multiline = $true
$logBox.ScrollBars = "Vertical"
$logBox.ReadOnly = $true
$logBox.Location = New-Object System.Drawing.Point(20, 414)
$logBox.Size = New-Object System.Drawing.Size(620, 112)
$logBox.Font = New-Object System.Drawing.Font("Consolas", 9)
$logBox.Text = "点击「开始卸载」后显示结果。"
$form.Controls.Add($logBox)

$startBtn = New-Object System.Windows.Forms.Button
$startBtn.Text = "开始卸载"
$startBtn.Location = New-Object System.Drawing.Point(430, 540)
$startBtn.Size = New-Object System.Drawing.Size(100, 30)
$form.Controls.Add($startBtn)
$cancelBtn = New-Object System.Windows.Forms.Button
$cancelBtn.Text = "取消"
$cancelBtn.Location = New-Object System.Drawing.Point(540, 540)
$cancelBtn.Size = New-Object System.Drawing.Size(100, 30)
$cancelBtn.Add_Click({ $form.Close() })
$form.Controls.Add($cancelBtn)

$startBtn.Add_Click({
    $startBtn.Enabled = $false
    $cancelBtn.Enabled = $false
    $browseBtn.Enabled = $false
    $backupChk.Enabled = $false
    $deleteChk.Enabled = $false
    $restoreChk.Enabled = $false
    $form.Text = "eNSP 克隆 卸载（正在清理，请稍候...）"
    [System.Windows.Forms.Application]::DoEvents()
    $backupDir = if ($backupChk.Checked) { $backupBox.Text.Trim() } else { "" }
    try {
        $r = Invoke-Uninstall $backupDir ([bool]$deleteChk.Checked) ([bool]$restoreChk.Checked)
        $logBox.Text = $r.output
        if ($r.code -eq 0) {
            $form.Text = "eNSP 克隆 卸载完成"
            [void][System.Windows.Forms.MessageBox]::Show($form,
                "卸载完成。`r`n`r`n" + $logBox.Text, "eNSP 克隆 卸载",
                "OK", "Information")
        } else {
            $form.Text = "eNSP 克隆 卸载未完全成功"
            [void][System.Windows.Forms.MessageBox]::Show($form,
                "卸载未完全成功，请查看下方日志后重试。`r`n`r`n" + $logBox.Text,
                "eNSP 克隆 卸载", "OK", "Warning")
        }
    } catch {
        $logBox.Text = "卸载失败：" + $_.Exception.Message
        [void][System.Windows.Forms.MessageBox]::Show($form, $logBox.Text, "eNSP 克隆 卸载", "OK", "Error")
    }
    $cancelBtn.Enabled = $true
    $cancelBtn.Text = "关闭"
})

$form.Add_Shown({
    if ($Silent) { $form.Close() }
})
[void]$form.ShowDialog()
try { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue } catch { }
try { $d = Split-Path -Parent $PSCommandPath; if ((Get-ChildItem -LiteralPath $d -Force -ErrorAction SilentlyContinue | Measure-Object).Count -eq 0) { Remove-Item -LiteralPath $d -Force -ErrorAction SilentlyContinue } } catch { }
