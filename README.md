<p align="center">
  <img src="src/local_meeting_ai/web/static/icons/mark.svg" width="80" alt="S2S">
</p>

<h1 align="center">Say2Save (S2S)</h1>

<p align="center"><strong>Grabá conversaciones, recuperá información y convertí tus reuniones en una memoria digital.</strong></p>

<p align="center">
  <a href="https://github.com/MorandiSantiago/Say2Save/releases/latest">Descargar para Windows x64</a> ·
  <a href="docs/DISTRIBUCION_WINDOWS.md">Instalar o actualizar</a> ·
  <a href="docs/NOTAS_0.9.9.md">Versión 0.9.9</a> ·
  <a href="docs/VOCES.md">Reconocer voces</a> ·
  <a href="LICENSE">Licencia MIT</a>
</p>

¿Cuántas veces necesitaste recordar algo que se dijo en una reunión, recuperar una decisión o encontrar un compromiso sin tener que escuchar toda la grabación?

**Say2Save (S2S)** es una aplicación de escritorio que permite grabar o importar conversaciones, transcribirlas automáticamente, diferenciar a los hablantes y almacenar la información de manera organizada para consultarla posteriormente.

Su objetivo no es solamente transformar audio en texto, sino hacer que las conversaciones sean una fuente de información accesible, útil y reutilizable.

## ¿Qué podés hacer con Say2Save?

- Grabar reuniones presenciales o virtuales.
- Importar grabaciones de audio y video.
- Visualizar la transcripción mientras se desarrolla una conversación.
- Diferenciar hablantes y reconocer voces previamente registradas con su consentimiento.
- Buscar palabras o frases en el historial de reuniones.
- Reproducir el momento exacto en el que se dijo algo.
- Corregir transcripciones y organizar conversaciones.

## Privacidad y autonomía

La transcripción y la búsqueda se realizan localmente en tu computadora. Una vez instalados los modelos necesarios, Say2Save puede funcionar sin conexión a Internet, sin una cuenta, sin suscripciones y sin enviar tus grabaciones a servicios externos. Si decidís conectarlo a otra aplicación, revisá cómo esa aplicación utiliza los datos.

Está pensado para profesionales, equipos de trabajo, estudiantes y cualquier persona que necesite recuperar información de sus conversaciones sin depender únicamente de su memoria o de anotaciones manuales.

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

**¿Querés que aparezcan nombres desde la primera reunión?** Con permiso de cada persona, guardá una muestra antes de empezar. También podés hacerlo después, desde una reunión grabada o importada.

| Cuándo | Qué hacer |
| --- | --- |
| Antes de grabar | En **Hablantes → Nuevo hablante**, grabá la voz de cada persona por separado o importá un WAV o MP3. Recomendamos un minuto de voz natural y sin ruido de fondo. También podés usar muestras más cortas. |
| Después de grabar | Abrí la reunión, entrá en **Hablantes** y escuchá varias intervenciones. Poné el nombre y elegí **Recuerda esta voz** para reconocerla en reuniones futuras. **Cambiar solo la etiqueta** modifica únicamente esa reunión. |

**Para agregar otra muestra sin importar una reunión**, abrí **Hablantes → Agregar muestras** junto al nombre, elegí un WAV o MP3, escuchalo y confirmá el permiso. Cada perfil admite hasta tres tomas.

**Si ya tenés un perfil y la aplicación no te reconoce**, vinculá tu voz desde la pestaña **Hablantes** de la reunión. Podés escuchar una muestra de esa conversación y agregarla al perfil para mejorar el reconocimiento en otras reuniones. Si elegís **Ahora no**, se conserva el nombre sin guardar audio adicional.

Los números de hablante pueden cambiar entre reuniones. Si alguien habla muy poco o la coincidencia es incierta, puede aparecer un número aunque ya exista un perfil. Guardar una voz tampoco cambia automáticamente las reuniones anteriores. [Cómo vincular un perfil, corregir nombres y resolver «Hablante pendiente»](docs/VOCES.md).

### Organizar y consultar la biblioteca

- **Biblioteca.** Buscá por título o por palabras de la transcripción. Usá etiquetas para organizar proyectos o elegí varias voces guardadas para encontrar reuniones en las que participaron todas esas personas.
- **Consultas desde otras aplicaciones.** En **Ajustes → MCP** podés conectar un cliente compatible, como Claude Desktop o Codex, para consultar la biblioteca local en modo de solo lectura. Revisá qué datos puede enviar ese cliente a terceros.

## Instalación y actualizaciones

1. Descargá el ZIP para Windows x64 desde [la última versión de Say2Save](https://github.com/MorandiSantiago/Say2Save/releases/latest). Elegí el paquete del instalador en la sección **Assets**. El archivo **Source code** contiene el código fuente.
2. Verificá la huella SHA-256, extraé el ZIP completo en una carpeta permanente con permiso de escritura y abrí **Instalar.exe**. La primera instalación necesita Internet para descargar los componentes y los modelos.
3. Abrí **Say2Save** desde el acceso directo. Para actualizar una instalación existente, cerrá la aplicación, guardá una copia de la carpeta de datos y ejecutá **Actualizar.bat** desde el paquete nuevo extraído por separado.

La [guía de Windows](docs/DISTRIBUCION_WINDOWS.md) incluye requisitos, instrucciones de actualización y los pasos para compilar desde el código.

**Durante la instalación**, el contador de Nemotron sigue avanzando mientras se prepara el entorno local. Si elegís **Continuar en segundo plano** al procesar una reunión, dejá abierta la aplicación para recibir el aviso de finalización, error o cancelación.

## Cómo funciona el procesamiento local

El instalador prepara Python, FFmpeg y los modelos para CPU. Say2Save usa **faster-whisper** para transcribir, **NVIDIA Nemotron** para separar las intervenciones y **TitaNet** para comparar voces con los perfiles guardados. La biblioteca se organiza en una base SQLite local. Consultá la [lista de componentes y modelos](docs/COMPONENTES.md) para conocer su procedencia.

Antes de grabar o compartir una conversación, acordá con quienes participan qué se va a guardar y quién tendrá acceso. Protegé la carpeta de datos y sus copias de seguridad, que pueden incluir grabaciones, transcripciones y perfiles de voz.

## Origen y licencia

Say2Save es una adaptación independiente de [Meet2Notes](https://github.com/estebanstifli/Meet2Notes), basada en [esta revisión del proyecto original](https://github.com/estebanstifli/Meet2Notes/commit/b75077e588f5623d48d9c9bac05aa428b4257c52). El trabajo en S2S se centró en el uso presencial en español, la revisión de voces, la búsqueda en la biblioteca local y la instalación y actualización en Windows.

El código conserva la [licencia MIT y el aviso de copyright original](LICENSE). Los [componentes de terceros](docs/COMPONENTES.md) tienen sus propios términos.
