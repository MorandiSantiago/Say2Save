# Say2Save en Windows

## Instalación desde un paquete verificado

Say2Save requiere Windows x64, .NET Framework 4.8 y Microsoft Edge WebView2 Runtime x64. Se necesita Internet para la preparación inicial. Si falta una biblioteca de Visual C++, consultá el [redistribuible x64 de Microsoft](https://aka.ms/vs/17/release/vc_redist.x64.exe).

1. Descargá el ZIP para Windows desde [Releases](https://github.com/MorandiSantiago/Say2Save/releases/latest). En PowerShell, reemplazá el nombre de ejemplo en `Get-FileHash .\Say2Save-win64.zip -Algorithm SHA256` por el del archivo descargado. Compará el resultado con la huella publicada para esa versión. Si difiere, detené la instalación.
2. Extraé el ZIP en una carpeta nueva y permanente con permisos de escritura. Abrí **Instalar.exe** y elegí **Instalar**. Si el paquete no está firmado, Windows puede mostrar una advertencia. Si Windows lo bloquea, mantené las protecciones activas.
3. Durante la preparación de Nemotron verás un contador. Las duraciones se guardan en `install-timing.tsv` junto al instalador. Como hay tareas simultáneas, consultá la fila `total` para saber cuánto tardó cada intento.
4. Cuando termine, abrí Say2Save desde el acceso directo. Importá una grabación de prueba autorizada, transcribila y buscá una frase después de cerrar y volver a abrir la aplicación.

La instalación descarga Python 3.12.10, FFmpeg y FFprobe, WebView2 SDK, paquetes de Python y modelos de voz. Los archivos instalados y la carpeta de datos pueden contener información privada. Distribuí únicamente el ZIP construido para la entrega.

## Actualización

Estas instrucciones se aplican a instalaciones gráficas compatibles de Say2Save desde la versión 0.9.4. Cerrá la aplicación. Guardá una copia de toda la carpeta de datos. Con Internet y espacio adicional para el entorno de Nemotron, desde el paquete nuevo extraído por separado, ejecutá **Actualizar.bat** e indicá la carpeta de la instalación existente. Si se interrumpe, repetí el comando y seguí el mensaje de recuperación. Verificá que puedas abrir las reuniones y reproducir sus audios antes de descartar respaldos.

## Compilar desde el código

Desde la raíz del repositorio, con PowerShell en Windows x64, Python 3.12, el compilador de .NET Framework y uv disponibles, ejecutá los siguientes comandos. Usá un directorio de salida nuevo para cada compilación.

```powershell
uv build --wheel --out-dir dist
powershell.exe -NoProfile -File scripts/windows_pilot/build-desktop.ps1 -Output dist/desktop
python scripts/windows_pilot/build.py dist/meet2notes-0.9.9-py3-none-any.whl dist/Say2Save-0.9.9-win64.zip --desktop dist/desktop
Get-FileHash dist/Say2Save-0.9.9-win64.zip -Algorithm SHA256
```

La rueda conserva el identificador técnico de Meet2Notes por compatibilidad. Los hashes de cada compilación pueden variar. El archivo [requirements-windows.txt](../scripts/windows_pilot/requirements-windows.txt) fija las dependencias del entorno principal. El [preparador](../scripts/windows_pilot/prepare-pilot.py) configura los modelos y el entorno adicional de diarización. Consultá los [componentes externos](COMPONENTES.md).
