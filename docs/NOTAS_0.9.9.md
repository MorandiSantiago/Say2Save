# Say2Save 0.9.9 para Windows x64

Esta versión fija las dependencias del entorno de Nemotron y aclara los mensajes de instalación, actualización y arranque. Conserva Base para el directo, Turbo para el texto final, Nemotron para separar hablantes y TitaNet Small para reconocer voces. Los modelos y los umbrales no cambian.

## Qué cambia para vos

- **Instalación.** Nemotron se prepara en paralelo con los demás modelos. El asistente muestra el tiempo de espera y registra las duraciones en `install-timing.tsv`. La duración total depende de la conexión y el equipo.
- **Hablantes.** Usá **Nuevo hablante** para crear un perfil con nombre único o **Agregar muestras** para incorporar una grabación con permiso, sin crear otra reunión. El reconocimiento aprovecha mejor las intervenciones breves, aunque puede dejar voces sin nombre.
- **Procesamiento.** Si elegís continuar en segundo plano, mantené abierta la aplicación para ver el resultado. Consultá el Registro de actividad en Ajustes.
- **Interfaz.** Se corrigieron los clics fuera de los controles generales y las etiquetas de hablante en la exportación de texto. La búsqueda por palabras sigue disponible. La pestaña de búsqueda avanzada queda oculta.

## Instalar o actualizar

1. Descargá `Say2Save-0.9.9-win64.zip`, `SHA256SUMS.txt` y `MANUAL_SAY2SAVE.md`. En PowerShell ejecutá `Get-FileHash .\Say2Save-0.9.9-win64.zip -Algorithm SHA256` y compará la huella con la publicada. Si difiere, detenete.
2. Extraé el ZIP en una carpeta nueva y corta. Con Internet, abrí **Instalar.exe** para una instalación nueva. Para actualizar desde 0.9.8, cerrá la aplicación, respaldá toda la carpeta de datos y ejecutá **Actualizar.bat** desde el ZIP extraído. Indicá la carpeta donde ya instalaste Say2Save.
3. La preparación puede descargar paquetes grandes. El entorno nuevo ocupa espacio adicional y se conserva el anterior para recuperación. Al terminar, abrí el acceso directo y probá la reproducción y la búsqueda. Consultá la [guía de uso](MANUAL_SAY2SAVE.md) para restaurar una copia.

## Límites y privacidad

El procesamiento de audio se realiza localmente. Usá grabaciones autorizadas. Revisá el texto y la atribución de las intervenciones. Una muestra adicional requiere consentimiento y puede no mejorar la identificación. Consultá [Voces](VOCES.md) antes de guardarla. Si conectás un cliente MCP externo, revisá cómo trata los datos que consulta.

Las versiones anteriores son históricas. La edición actual trabaja en una PC. El identificador técnico `meet2notes` se conserva por compatibilidad. Say2Save deriva de [Meet2Notes](https://github.com/estebanstifli/Meet2Notes). Se mantienen los créditos originales y la [licencia MIT](../LICENSE). Los [componentes externos](COMPONENTES.md) conservan sus propias licencias.
