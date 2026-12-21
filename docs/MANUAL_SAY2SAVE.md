# Say2Save · Guía de uso de 0.9.9

## Si ya usás Say2Save 0.9.8

1. Terminá el procesamiento, cerrá Say2Save y respaldá la carpeta de datos.
2. Verificá el ZIP con SHA256SUMS.txt y extraelo en una carpeta nueva, fuera de la instalación anterior.
3. Con Internet disponible, ejecutá **Actualizar.bat** desde la carpeta nueva y elegí la carpeta anterior que contiene **Say2Save.exe**. Conservá esa carpeta aunque su nombre tenga la versión anterior.
4. Abrí Say2Save desde el acceso directo. Revisá las reuniones, escuchá un audio y comprobá las voces guardadas. La actualización prepara por separado los componentes de Nemotron. Puede tardar varios minutos y requiere espacio adicional. Conservá el entorno anterior junto con el respaldo. Los nombres guardados y los umbrales de reconocimiento se mantienen.

## Empezar en Windows x64

Para una instalación nueva, verificá el SHA-256 indicado en SHA256SUMS.txt y extraé el ZIP completo en una carpeta corta con permiso de escritura. Con Internet, abrí **Instalar.exe** y elegí **Instalar**. Conservá la carpeta extraída. Después abrí **Say2Save** desde el escritorio. La instalación inicial descarga componentes y modelos. Una vez preparados, podés trabajar sin Internet.

Si ya usás el piloto gráfico, seguí la sección de actualización al final de esta guía. Evitá mezclar los archivos de dos versiones.

## De la grabación a la búsqueda

1. Acordá con quienes participen qué vas a grabar, para qué y con quién lo vas a compartir. Creá una reunión y elegí importar un archivo o grabar. Al grabar, seleccioná el micrófono o la fuente del sistema que corresponda.
2. Para ver texto provisional, activá **Transcribir durante la grabación** antes de iniciar. Al terminar, detené la captura y solicitá el pase final y la identificación de hablantes. El texto provisional puede cambiar.
3. Reproducí cada fragmento dudoso, corregí el texto y revisá las etiquetas de los participantes. Guardá los cambios. Volvé a la biblioteca con **S2S** y buscá una palabra corregida. Si hay varias versiones de una reunión, comprobá cuál está activa.
4. Para consultar desde un cliente compatible, abrí **Ajustes → MCP** en la aplicación y seguí las instrucciones del cliente. Mantené Say2Save abierto. Un cliente externo puede enviar el contenido consultado a su proveedor. Usalo solo si está autorizado.

## Elegir el idioma

En **Ajustes → Transcripción** elegí el idioma que se habla en el audio o la detección automática y guardá el cambio. Con **Otros idiomas…** podés abrir la lista completa. Elegir el idioma de entrada no traduce la conversación.

## Cómo reconocer voces en Say2Save

**Si querés que aparezcan nombres desde la primera reunión, guardá antes una muestra de cada persona que acepte participar.** Si la reunión ya ocurrió, podés crear los perfiles a partir de la grabación. No hace falta reunir a todos otra vez.

Say2Save primero separa las intervenciones y después compara las voces con los perfiles guardados en esta computadora. Los números de hablante corresponden a una reunión. «Hablante 1» puede ser otra persona en la siguiente.

### Antes de la reunión

1. Pedí permiso para guardar la voz y usarla en futuras reuniones. Abrí **Hablantes → Nuevo hablante** en el menú principal.
2. Escribí un nombre único. Las mayúsculas y los espacios adicionales no distinguen dos perfiles. Si dos personas se llaman igual, usá también el apellido. Elegí **Grabar con micrófono** o **Importar WAV o MP3**.
3. Para grabar, elegí el micrófono, confirmá el consentimiento y grabá a una sola persona hablando con naturalidad. Recomendamos un minuto, pero podés detener la grabación antes. Evitá música, voces de fondo y cambios de distancia al micrófono.
4. Escuchá la muestra y elegí **Guardar voz**. Repetí el proceso con cada participante que quiera tener un perfil.
5. En **Ajustes → Hablantes**, verificá que esté activo **Reconocer voces guardadas**. Al procesar la reunión, activá la identificación de hablantes.

Si importás dos tomas, seleccionalas juntas con Ctrl y clic. Usá dos grabaciones distintas de la misma persona. Cada una debe durar entre 1,5 segundos y 5 minutos. Las dos se guardan en un mismo perfil y se eliminan juntas. El micrófono se detiene automáticamente al minuto. Si una persona interviene muy poco en una reunión, puede ser difícil reconocerla incluso con una buena muestra.

### Desde una reunión grabada o importada

1. Abrí **Reuniones**, elegí la reunión procesada y entrá en su pestaña **Hablantes**.
2. Escuchá varias intervenciones de cada hablante. Si bajo un mismo número se mezclan voces, corregí las atribuciones antes de guardar una muestra o usá una grabación individual.
3. Cambiá el nombre genérico por el de la persona y presioná **Enter**. Si tiene un perfil, elegí la voz guardada y escuchá la muestra antes de vincularla.
4. Si es una persona nueva y dio su consentimiento, elegí **Recuerda esta voz** para guardar su perfil. Si solo querés mostrar el nombre en esa reunión, elegí **Cambiar solo la etiqueta**.
5. Repetí el proceso con los demás participantes. Para quienes ya tienen un perfil, evitá crear otro cada vez que aparezcan con un número distinto.

Por ejemplo, si Lucía figura como «Hablante 3» y guardás su voz, Say2Save podrá mostrar «Lucía» cuando vuelva a hablar en otra reunión, aunque sea la primera persona en intervenir. Revisá siempre la coincidencia antes de atribuirle una decisión o una tarea.

### Agregar muestras a un perfil

**Desde un archivo.** Abrí **Hablantes** y elegí **Agregar muestras** junto al nombre. Seleccioná un WAV o MP3 de entre 1,5 segundos y 5 minutos. Escuchalo para comprobar que solo se oye a esa persona, confirmá su consentimiento y elegí **Agregar al perfil**. El archivo se guarda como muestra de voz sin crear una reunión.

**Desde una reunión.** Si Lucía usó otro micrófono y la aplicación no la reconoció, podés agregar una muestra de esa conversación.

1. En la reunión, abrí **Hablantes → Gestionar identidad del hablante**. Elegí el perfil de Lucía, escuchá la referencia y pulsá **Vincular voz guardada**.
2. Si hay suficiente audio de esa persona por separado, aparece **Mejorar el reconocimiento de Lucía**. Reproducí la muestra propuesta, de hasta 30 segundos. Puede reunir varias intervenciones de la misma persona.
3. Si escuchás otras voces o falta el permiso de Lucía, elegí **Ahora no**. Su nombre queda vinculado en la reunión. Si la muestra es correcta y Lucía está de acuerdo, confirmá su consentimiento y elegí **Agregar al perfil**.

Say2Save admite **tres tomas por perfil** contando las originales. Si importaste dos juntas, podés agregar una más. Cada reunión aporta como máximo una toma adicional a ese perfil. Las coincidencias automáticas nunca agregan muestras. Los cambios se usan en las próximas identificaciones y no reemplazan nombres en otras reuniones ya procesadas.

**Para escuchar o quitar una toma**, abrí **Hablantes** desde el menú principal y seleccioná **Agregar muestras** en el perfil. Elegí **Quitar muestra** y confirmá. Se conservan la muestra original y las etiquetas de las reuniones. Si llegaste al límite, quitá una toma adicional antes de agregar otra.

**Privacidad.** Borrar la reunión no borra la muestra guardada en el perfil. Si querés eliminarla, quitá la toma o eliminá el perfil completo. Las copias de seguridad previas pueden contener ese audio.

### Si el nombre no aparece o es incorrecto

- **Aparece «Hablante 1» aunque guardaste la voz.** Se detectó una voz, pero el sistema puede no tener suficiente evidencia para asignarle un nombre. En la pestaña **Hablantes** de esa reunión, elegí **Gestionar identidad del hablante**, seleccioná el perfil, escuchá la muestra y pulsá **Vincular voz guardada**. También podés hacerlo para corregir un nombre incorrecto.
- **Aparece «Hablante pendiente» en una palabra.** El sistema no pudo asignar ese fragmento a una voz con suficiente seguridad. Escuchalo en **Transcripción** y elegí el hablante correcto en la fila. Esto puede pasar al comienzo de una frase después de una pausa.
- **Guardaste la muestra después de procesar una reunión.** Las reuniones anteriores conservan sus etiquetas. Podés vincular el perfil manualmente o usar **Reconstruir identificación** en la reunión y revisar las asignaciones resultantes. Si ya hiciste correcciones y solo falta un nombre, conviene vincularlo manualmente.

Los perfiles y las muestras se guardan en esta computadora. Para dejar de usar una voz, eliminá su perfil desde **Hablantes** y elegí qué hacer con las etiquetas anteriores.

## Si algo falla

| Síntoma | Qué hacer |
| --- | --- |
| El instalador no avanza | Comprobá conexión, espacio y permisos de escritura. Reintentá en la misma carpeta. Si Windows bloquea el ejecutable sin firma, conservá el mensaje y mantené activas las protecciones. |
| No se oye la grabación | Revisá permisos del micrófono en Windows y la fuente elegida. Hacé una prueba breve y escuchala antes de continuar. |
| Se cerró la aplicación durante la captura | Tras un cierre ordenado, buscá la reunión, comprobá el audio e iniciá la transcripción si falta. Un corte de energía puede dejar un WAV incompleto. Conservá una copia antes de intentar recuperarlo. |
| Un nombre es incorrecto | Revisá el turno y corregí la etiqueta. Si hay varias voces en la muestra, volvé a crear el perfil con audio limpio. |
| Falta un resultado | Quitá los filtros, comprobá la versión activa y buscá una palabra del texto guardado. |
| MCP no responde | Verificá que Say2Save esté abierto y que el cliente use la dirección local y el puerto indicados en la configuración. |

## Actualizar y recuperar

Terminá las tareas y cerrá la aplicación. Guardá una copia privada de toda la carpeta de datos, incluidos base, audios y perfiles. Verificá el ZIP nuevo, extraelo aparte y ejecutá **Actualizar.bat** desde la carpeta nueva. Indicá la ruta de la instalación anterior. Abrí la aplicación desde la instalación actualizada y revisá versión, reuniones, audios, voces, preferencias y búsqueda.

Si se interrumpe el reemplazo, repetí **Actualizar.bat** desde el kit nuevo. Si informa que restauró la versión anterior, reintentá la actualización. Conservá los respaldos privados `.s2s-backup-*`. Para volver a una copia, cerrá la aplicación, apartá la carpeta afectada y restaurá la copia completa en su ubicación original con la versión correspondiente. Evitá publicar registros, grabaciones o rutas personales.
