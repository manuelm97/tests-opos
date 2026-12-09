@echo off
echo Creando acceso directo "Oposiciones C1 Informatica" en tu Escritorio...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $desktop = [Environment]::GetFolderPath('Desktop'); $s = $ws.CreateShortcut((Join-Path $desktop 'Oposiciones C1 Informatica.lnk')); $s.TargetPath = 'wscript.exe'; $s.Arguments = '\"%~dp0Iniciar_Oposiciones_C1.vbs\"'; $s.WorkingDirectory = '%~dp0'; $s.IconLocation = '%~dp0static\icon.ico,0'; $s.Description = 'Tests Oficiales Oposiciones C1.2003 Informatica Junta de Andalucia'; $s.Save()"
echo Listo! Ya tienes el acceso directo en tu Escritorio.
pause
