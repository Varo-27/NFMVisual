# NFMVisual

## Intención

Conectar el conocimiento del podcast *No es el fin del mundo*.

En sus episodios se suelen nombrar otros que ya hicieron, o que dicen que van a
hacer y terminaron haciendo. La idea es un reproductor web donde esas referencias
aparezcan mientras se escucha y, con todo conectado, poder verlo como un grafo.

## El reproductor

- Los audios salen de YouTube.
- Controles propios para manejar el audio.
- Sin capítulos: los vídeos del canal no los traen (los de Spotify son
  automáticos), así que la barra de progreso es continua.
- Transcripción con los hablantes identificados.
- Las referencias a otros episodios.

## Pipeline previsto

1. Transcribir el episodio.
2. Diarizarlo.
3. Pasarlo por una IA que detecte las referencias, comparándolas con la lista de
   los episodios.
4. Revisar a mano las dudosas (va aparte).

## Estado

- Progreso, decisiones, pendiente y siguiente paso: `docs/continuar.md`.

- Pipeline programado:
  - `backend/pipeline/`: los jobs de GPU. Transcripción y diarización con
    WhisperX y pyannote; nombres y referencias con Qwen3-14B en Ollama.
  - `backend/orquestador/`: sincroniza el canal, envía lotes, recoge los
    resultados y los guarda en Supabase.
  - `backend/cesga/`: entorno y jobs de Slurm.
- La base de datos está montada (`supabase/migrations/`) y tiene la lista de los
  263 episodios.
- El pipeline funciona de principio a fin en el CESGA (prueba del 2026-12-24 con
  un episodio). Cada voz tiene una huella por episodio (`personas` y `huellas`).
  Siguiente paso: recoger el último lote y revisar a mano las primeras voces (`voces`).
- El frontend (Astro + Svelte) es un prototipo con datos de ejemplo cuyo diseño
  no gustó.

## Por decidir

- El grafo, que es lo último: en 2D o en 3D.
