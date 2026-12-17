# NFMVisual

## Intención

Conectar el conocimiento del podcast *No es el fin del mundo*.

En sus episodios se suelen nombrar otros que ya hicieron, o que dicen que van a
hacer y terminaron haciendo. La idea es un reproductor web donde esas referencias
aparezcan mientras se escucha y, con todo conectado, poder verlo como un grafo.

## El reproductor

- Los audios salen de YouTube.
- Controles propios para manejar el audio.
- Marcas de tiempo por capítulo, sacadas de los metadatos del vídeo.
- Transcripción con los hablantes identificados.
- Las referencias a otros episodios.

## Pipeline previsto

1. Transcribir el episodio.
2. Diarizarlo.
3. Pasarlo por una IA que detecte las referencias, comparándolas con la lista de
   los 300 episodios.
4. Revisar a mano las dudosas (va aparte).

## Estado

- `backend/transcription/main.py` descarga el audio, lo transcribe, lo diariza y
  exporta a JSON y Markdown. La detección de referencias no existe todavía.
- Ahora mismo no hay hardware para ejecutar las transcripciones.
- El foco actual es solo el frontend (Astro).

## Por decidir

- El diseño del frontend.
- El grafo, que es lo último: en 2D o en 3D.
