# Tests Oposiciones C1.2003 Informática — Junta de Andalucía (Python)

Aplicación web en **Python (Flask + SQLite)** para practicar exámenes tipo test oficiales del **Cuerpo de Ayudantes Técnicos, Opción Informática (C1.2003)** de la **Junta de Andalucía (IAAP)**.

## Banco oficial incluido
Todas las preguntas y respuestas han sido extraídas directamente de los cuestionarios y plantillas oficiales publicados en el portal del IAAP de la Junta de Andalucía (`https://www.juntadeandalucia.es/organismos/iaap/areas/empleo-publico/cuestionarios/detalle/13399.html`):
- **8 exámenes oficiales completos** (OEP 2024 PI, OEP 2023 PI, OEP 2023 Libre, OEP 2021 PI, OEP 2019 Estabilización 1º Ej., OEP 2019 Estabilización 1º Ej. Extraordinario, OEP 2019 Estabilización 2º Ej. Supuesto A y Supuesto B).
- **698 preguntas oficiales verificadas** con sus respuestas oficiales almacenadas en `data/oposiciones.db` y exportadas en `data/questions_bank.json`.

## Funcionalidades
- **Test Corto (15 preguntas al azar)**, **Test Similar (50 preguntas al azar)**, **Simulacro Oficial (100 preguntas, 120 min, penalización oficial)** y **Test Personalizado**.
- **Mezcla aleatoria** entre todos los exámenes o filtrando convocatorias concretas, con opción de priorizar preguntas falladas/no vistas.
- **Historial completo en SQLite** de todos los tests realizados, notas sobre 10, estadísticas por convocatoria, revisión pregunta por pregunta y botón de *"Repetir solo los fallos"*.
- **Explorador del Banco Oficial** con búsqueda instantánea por texto y convocatoria.

## Arranque como App de Escritorio (1 clic) y uso en Teléfonos

- **1 clic en Windows (sin ventana de consola):** abre `Oposiciones C1 Informatica.lnk` (o `Iniciar_Oposiciones_C1.vbs`) dentro de esta carpeta. Se abrirá como ventana de aplicación de escritorio independiente y el servidor se cerrará automáticamente al cerrar la ventana.
- **Poner icono en tu Escritorio:** haz doble clic en `Crear_Acceso_Directo_Escritorio.bat`.
- **Usar en teléfono (Android APK / iPhone PWA) con sincronización bidireccional:**
  1. Con la app abierta en el PC, pulsa **📱 Móvil / QR** arriba a la derecha y escanea el código QR desde tu teléfono (en el mismo Wi-Fi).
  2. En Android pulsa **📦 Descargar APK Android** para instalar la app nativa (`Oposiciones_C1_Informatica.apk`, con las 698 preguntas oficiales integradas 100% offline). En iPhone usa *Compartir → Añadir a pantalla de inicio*.
  3. Pulsa **🔄 Sincronizar** (o vuelve a escanear el QR → **🔄 Abrir y Sincr. en App**) para fusionar en ambos sentidos los tests hechos en el móvil y en el PC.
  4. Si Windows Firewall bloquea el acceso desde el móvil, ejecuta `Permitir_Acceso_Movil.bat` como administrador una única vez.

### Arranque manual por consola
```powershell
cd C:\wamp64\www\oposiciones_c1_informatica
.\.venv\Scripts\python.exe desktop_app.py
```

## Tests automatizados

```powershell
.\.venv\Scripts\pytest.exe
```
