<p align="center">
  <img src="src/local_meeting_ai/web/static/icons/mark.svg" width="80" alt="S2S">
</p>

<h1 align="center">Say2Save</h1>

<p align="center"><strong>Grabá reuniones presenciales o importá conversaciones. Buscá una frase y volvé a escucharla.</strong></p>

<p align="center">
  <a href="https://github.com/MorandiSantiago/Say2Save/releases/latest">Descargar para Windows x64</a> ·
  <a href="docs/DISTRIBUCION_WINDOWS.md">Instalar o actualizar</a> ·
  <a href="#compartir-con-tu-equipo">Compartir con tu equipo</a> ·
  <a href="LICENSE">Licencia MIT</a>
</p>

**Say2Save (S2S)** es una aplicación de escritorio para convertir conversaciones en una biblioteca de transcripciones que podés buscar, corregir y escuchar. En una reunión presencial basta con el micrófono de la computadora. Si ya tenés la conversación grabada, podés importar el archivo de audio o video.

La transcripción y la búsqueda por texto se ejecutan en tu PC. Después de descargar los modelos podés trabajar sin Internet, sin una cuenta de Say2Save y sin pagar por minuto de audio.

## ¿Quién quedó en enviar el presupuesto?

En este ejemplo, la palabra **presupuesto** aparece en dos reuniones. En la primera, Lucía confirma que lo termina hoy y lo envía al cliente el viernes. En la segunda, Martín habla de otro presupuesto, el de impresión.

[![Búsqueda de «presupuesto» en dos reuniones. Cada resultado muestra el momento, el hablante y la frase completa.](docs/busqueda.png)](docs/busqueda.png)

Abrí la coincidencia de **0:11** para volver a la conversación de Lucía. Podés escuchar el fragmento, leer qué se dijo antes y después, corregir el texto o cambiar la persona a la que se atribuyó la frase.

[![Transcripción en modo oscuro con las intervenciones de Martín y Lucía, controles de reproducción y edición por fragmento.](docs/transcripcion.png)](docs/transcripcion.png)

_Las capturas muestran conversaciones ficticias. [Ver la biblioteca en modo claro](docs/indigo.png) · [Verla en modo oscuro](docs/estudio.png)_

## Dos formas de empezar

| Si estás en una reunión presencial | Si ya tenés la conversación grabada |
| --- | --- |
| Abrí **Nueva reunión**, elegí el micrófono y comprobá el nivel de entrada. | En **Reuniones**, elegí **Importar grabación** y seleccioná el archivo. |
| Activá la transcripción en vivo si querés seguir el texto provisional. Al terminar, detené la captura y elegí el procesamiento final. | Asigná un título o conservá el nombre del archivo. Iniciá la transcripción y, si intervienen varias personas, elegí identificar hablantes. |

También podés capturar el audio del sistema o combinarlo con el micrófono. El importador admite **WAV, MP3, M4A, FLAC, OGG, AAC, MP4, MKV, WebM y MOV**.

<details>
<summary>Ver cómo importar una conversación</summary>

![Ventana Importar una grabación con el área para soltar un archivo y el campo de título opcional.](docs/importacion.png)

</details>

## Reconocer voces y organizar reuniones

- **Hablantes.** Say2Save separa las intervenciones. Podés escuchar los fragmentos de una persona, asignarle un nombre y corregir atribuciones. Las voces superpuestas o el ruido pueden causar errores.
- **Voces guardadas.** Con permiso de la persona, guardá una intervención o importá una o dos muestras de su voz. Say2Save puede sugerir su nombre en futuras reuniones. Revisá la coincidencia antes de darla por válida.
- **Biblioteca.** Buscá por título o por palabras de la transcripción. Usá etiquetas para organizar proyectos o elegí varias voces guardadas para encontrar reuniones en las que participaron todas esas personas.
- **Consultas desde otras aplicaciones.** En **Configurar MCP** podés conectar un cliente compatible, como Claude Desktop o Codex, para consultar la biblioteca local en modo de solo lectura. Revisá qué datos puede enviar ese cliente a terceros.

## Compartir con tu equipo

Las reuniones quedan en tu biblioteca local hasta que decidís compartirlas. Podés pertenecer a varios grupos y elegir **un único grupo por reunión**.

1. Prepará una carpeta vacía por equipo, fuera de la biblioteca. Compartila con permiso de lectura y escritura únicamente con las personas autorizadas.
2. En **Configuración → General → Grupos de reuniones**, indicá un nombre y la ruta de la carpeta. Una persona elige **Crear grupo**. Las demás eligen **Unirme a un grupo** con la ruta de esa misma carpeta en su PC.
3. En **Reuniones**, usá **Compartir con…** y confirmá el destino. Cuando la transcripción esté completa, Say2Save intercambiará el audio, el texto, las notas, las etiquetas y las correcciones mientras la aplicación esté abierta. Los demás equipos reciben la reunión procesada sin tener que transcribirla de nuevo.

> **Antes de compartir**, comprobá los permisos de la carpeta. Say2Save depende del sistema de archivos o del servicio que uses para sincronizarla y no cifra los paquetes. Una vez confirmada la asignación, no podés cambiar de grupo. Pausar el intercambio no retira las copias entregadas. Los perfiles de voz guardados quedan en tu equipo, aunque el audio compartido contiene las voces de los participantes.

## Instalación y actualizaciones

1. Descargá el ZIP para Windows x64 desde [la última versión de Say2Save](https://github.com/MorandiSantiago/Say2Save/releases/latest). Elegí el paquete del instalador en la sección **Assets**. El archivo **Source code** contiene el código fuente.
2. Verificá la huella SHA-256, extraé el ZIP completo en una carpeta permanente con permiso de escritura y abrí **Instalar.exe**. La primera instalación necesita Internet para descargar los componentes y los modelos.
3. Abrí **Say2Save** desde el acceso directo. Para actualizar una instalación existente, cerrá la aplicación, guardá una copia de la carpeta de datos y ejecutá **Actualizar.bat** desde el paquete nuevo extraído por separado.

La [guía de Windows](docs/DISTRIBUCION_WINDOWS.md) incluye requisitos, instrucciones de actualización y los pasos para compilar desde el código.

## Cómo funciona el procesamiento local

El instalador prepara Python, FFmpeg y los modelos para CPU. Say2Save usa **faster-whisper** para transcribir, **NVIDIA Nemotron** para separar las intervenciones y **TitaNet** para comparar voces con los perfiles guardados. La biblioteca se organiza en una base SQLite local. Consultá la [lista de componentes y modelos](docs/COMPONENTES.md) para conocer su procedencia.

Antes de grabar o compartir una conversación, acordá con quienes participan qué se va a guardar y quién tendrá acceso. Protegé la carpeta de datos y sus copias de seguridad, que pueden incluir grabaciones, transcripciones y perfiles de voz.

## Origen y licencia

Say2Save es una adaptación independiente de [Meet2Notes](https://github.com/estebanstifli/Meet2Notes), basada en [esta revisión del proyecto original](https://github.com/estebanstifli/Meet2Notes/commit/b75077e588f5623d48d9c9bac05aa428b4257c52). El trabajo en S2S se centró en el uso presencial en español, la revisión de voces, el intercambio de reuniones entre grupos y la instalación y actualización en Windows.

El código conserva la [licencia MIT y el aviso de copyright original](LICENSE). Los [componentes de terceros](docs/COMPONENTES.md) tienen sus propios términos.
