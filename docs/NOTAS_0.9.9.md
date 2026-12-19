# Say2Save 0.9.9 para Windows x64

Esta versión fija las dependencias del entorno de Nemotron y aclara los mensajes de instalación, actualización y arranque. Conserva Base para el directo, Turbo para el texto final, Nemotron para separar hablantes y TitaNet Small para reconocer voces. Los modelos y los umbrales no cambian.

## Instalar o actualizar

1. Descargá `Say2Save-0.9.9-win64.zip`, `SHA256SUMS.txt` y `MANUAL_SAY2SAVE.md`. En PowerShell ejecutá `Get-FileHash .\Say2Save-0.9.9-win64.zip -Algorithm SHA256` y compará la huella con la publicada. Si difiere, detenete.
2. Extraé el ZIP en una carpeta nueva y corta. Con Internet, abrí **Instalar.exe** para una instalación nueva. Para actualizar desde 0.9.8, cerrá la aplicación, respaldá toda la carpeta de datos y ejecutá **Actualizar.bat** desde el ZIP extraído. Indicá la carpeta donde ya instalaste Say2Save.
3. La preparación puede descargar paquetes grandes. El entorno nuevo ocupa espacio adicional y se conserva el anterior para recuperación. Al terminar, abrí el acceso directo y probá la reproducción y la búsqueda. Consultá la [guía de uso](MANUAL_SAY2SAVE.md) para restaurar una copia.

## Límites y privacidad

El procesamiento de audio se realiza localmente. Usá grabaciones autorizadas. Revisá el texto y la atribución de las intervenciones. Una muestra adicional requiere consentimiento y puede no mejorar la identificación. Consultá [Voces](VOCES.md) antes de guardarla. Si conectás un cliente MCP externo, revisá cómo trata los datos que consulta.

Las versiones anteriores son históricas. La edición actual trabaja en una PC. El identificador técnico `meet2notes` se conserva por compatibilidad. Say2Save deriva de [Meet2Notes](https://github.com/estebanstifli/Meet2Notes). Se mantienen los créditos originales y la [licencia MIT](../LICENSE). Los [componentes externos](COMPONENTES.md) conservan sus propias licencias.
