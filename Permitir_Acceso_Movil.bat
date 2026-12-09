@echo off
echo Abriendo puerto TCP 5050 en red privada para acceder desde tu telefono por Wi-Fi...
netsh advfirewall firewall delete rule name="Oposiciones C1 Informatica (5050)" >nul 2>&1
netsh advfirewall firewall add rule name="Oposiciones C1 Informatica (5050)" dir=in action=allow protocol=TCP localport=5050 profile=private
if %errorlevel% equ 0 (
    echo Regla creada correctamente. Ya puedes escanear el QR desde tu telefono en la misma red Wi-Fi.
) else (
    echo Haz clic derecho sobre este archivo y pulsa "Ejecutar como administrador".
)
pause
