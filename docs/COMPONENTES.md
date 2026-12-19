# Componentes de la instalación de Windows

El instalador conectado contiene el código de Say2Save y sus lanzadores. Descarga los componentes externos durante la preparación. La licencia del proyecto se incluye en [LICENSE](../LICENSE).

| Uso | Componentes y procedencia |
| --- | --- |
| Entorno y ventana | [Python](https://www.python.org/), [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) y .NET Framework |
| Lectura y conversión de audio | [FFmpeg y FFprobe](https://github.com/GyanD/codexffmpeg/releases/tag/7.1.1), [PyAV](https://github.com/PyAV-Org/PyAV) |
| Transcripción | [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Base](https://huggingface.co/Systran/faster-whisper-base) y [Turbo](https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo) |
| Separación de hablantes | [NVIDIA Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) |
| Reconocimiento de voces | [TitaNet Small](https://catalog.ngc.nvidia.com/orgs/nvidia/nemo/models/titanet_small/1.19.0) y [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) |

Las versiones y huellas del entorno principal figuran en [requirements-windows.txt](../scripts/windows_pilot/requirements-windows.txt). El [instalador](../scripts/windows_pilot/pilot-setup.ps1) identifica las descargas y el [preparador](../scripts/windows_pilot/prepare-pilot.py) selecciona los modelos. El [entorno de Nemotron](../src/local_meeting_ai/adapters/diarization/nemotron3.py) del paquete Windows usa [versiones y hashes fijos](../src/local_meeting_ai/adapters/diarization/nemotron-windows.txt) y el archivo fuente de Transformers con revisión y SHA-256 en el adaptador. También utiliza dependencias del entorno principal.

Antes de redistribuir una instalación completa, revisá los términos y avisos de cada binario y modelo específico. El paquete de prueba se entrega sin esos binarios externos ni pesos.
