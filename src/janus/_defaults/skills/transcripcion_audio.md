---
name: Transcripcion de Audio con Whisper
description: Transcribir audio o video localmente con Whisper y yt-dlp.
---

# Transcripcion de Audio con Whisper

## Descripcion
Skill para transcribir audio/video usando Whisper (OpenAI, open source MIT).
Descarga el audio con yt-dlp y lo transcribe localmente sin servicios externos.

## Dependencias
- `yt-dlp` (pip install --break-system-packages yt-dlp)
- `openai-whisper` (pip install --break-system-packages openai-whisper)
- `ffmpeg` (sistema)

## Script disponible
- `transcribir_audio.py` - transcriptor generico reutilizable

## Uso

### 1. Descargar audio de YouTube
```
yt-dlp -x --audio-format mp3 -o "/tmp/audio.mp3" <URL_DEL_VIDEO>
```

### 2. Transcribir con el script
```
python3 transcribir_audio.py /tmp/audio.mp3 --model tiny --idioma es
```

### 3. O directamente con Python
```
python3 -c "
import whisper
model = whisper.load_model('tiny')
result = model.transcribe('/tmp/audio.mp3', language='es')
print(result['text'])
"
```

## Modelos disponibles
| Modelo  | Velocidad | Precision | Tamanio |
|---------|-----------|-----------|---------|
| tiny    | muy rapido| basica    | ~75MB   |
| base    | rapido    | buena     | ~145MB  |
| small   | medio     | muy buena | ~460MB  |
| medium  | lento     | excelente | ~1.5GB  |
| large   | muy lento | optima    | ~3GB    |

## Notas
- Usar `tiny` o `base` para transcripciones rapidas
- Usar `medium` o `large` cuando se necesita alta precision
- El audio se procesa localmente, sin subir datos a la nube
- Soporta cualquier idioma que hable el audio
