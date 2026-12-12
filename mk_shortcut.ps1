$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$vbs = Join-Path $here 'background.vbs'
$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'ScaleBridge.lnk'
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = 'wscript.exe'
$s.Arguments = '"' + $vbs + '"'
$s.WorkingDirectory = $here
$s.Description = 'keep-scale-bridge'
$s.Save()
if (Test-Path $lnk) { Write-Output "OK $lnk"; exit 0 } else { Write-Output 'FAIL'; exit 1 }
