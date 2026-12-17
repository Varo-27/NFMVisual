# Reproductor de NFMVisual, primera versión

## Context
El proyecto quiere que las referencias a episodios, libros y artículos aparezcan
mientras se escucha *No es el fin del mundo*. El frontend es todavía la página de
ejemplo de Astro. Se construye la pantalla del reproductor según el esquema
`image.png` (raíz del proyecto), de forma simple.

## La pantalla (según `image.png`)
- **Panel principal:** barra azul con título, retroceder, play/pausa, avanzar,
  volumen y velocidad. Debajo, la barra de progreso.
- **Pines** bajo la barra, en el minuto en que se nombra cada referencia. Al
  pulsar uno se despliega un globo grande gris que apunta a él; al volver a
  pulsarlo se cierra. **Nunca se abre solo.**
- **Panel derecho:** botón `>` para plegarlo, vídeo arriba y transcripción
  (con hablantes) debajo.

**Sin capítulos:** los vídeos del canal no los traen (comprobado en los 12 más
recientes). La barra es continua, sin segmentos, y arriba va el título del episodio.

## Enfoques considerados
- **Solo Astro + TypeScript:** nada nuevo, pero cada cambio de pantalla se escribe a mano.
- **Astro + Svelte (elegido por ti):** la pantalla se actualiza sola según el
  segundo del audio; añade una herramienta que aprender.

En ambos, vídeo y audio salen del reproductor incrustado de YouTube (IFrame API).

## Decisiones mías (corrígelas si quieres)
- El pin se ilumina cuando la reproducción llega a su momento.
- Retroceder y avanzar saltan 10 s. Velocidad: 1, 1.25, 1.5, 2. El altavoz silencia
  y muestra un control de volumen.
- La transcripción sigue al audio; pulsar una frase salta a ella.
- El globo muestra tipo, título, minuto y enlace si lo hay.
- Estilo elegido tras ver tres maquetas: oscuro morado con acento verde, iconos Lucide,
  sin emojis; el esquema solo fija la disposición. No se reutiliza el diseño del prototipo anterior.
- Solo escritorio.
- Episodio: `CVFH-x7XZoM`, el de `backend/transcription/main.py`. La transcripción y
  las referencias son **inventadas y marcadas como ejemplo** hasta que haya pipeline.
- Al plegar el panel el vídeo sigue cargado para que no se corte el audio. Ojo: las
  condiciones de YouTube piden que su reproductor esté visible; habrá que revisarlo
  antes de publicar la web.

**Fuera:** capítulos, grafo, detección de referencias, varios episodios, móvil.

## Archivos (en `frontend/`)
- `package.json`, `astro.config.mjs`, `svelte.config.js`: `pnpm astro add svelte`.
- `src/pages/index.astro`: carga `<Player client:only="svelte" />`.
- `src/data/episode.json`: `{ videoId, title, references: [{t, type, title, url?}],
  transcript: [{start, end, speaker, text}] }`. `transcript` usa los campos de los
  `segments` que exporta `exportar_resultados` en `backend/transcription/main.py`.
- `src/lib/youtube.ts`: carga la IFrame API y expone play, pausa, salto, volumen,
  velocidad y segundo actual.
- `src/lib/time.ts`: funciones puras (formato de tiempo, posición del pin, frase
  activa, pin alcanzado), con pruebas en `time.test.ts` (Vitest).
- `src/components/`: `Player.svelte` (estado y reparto), `Controls.svelte`,
  `ProgressBar.svelte` (con pines y globo), `Sidebar.svelte`, `Transcript.svelte`.

También en la raíz: quitar de `CLAUDE.md` las marcas de capítulo desde los metadatos.

## Pasos tras aprobar
1. Guardar este diseño en `docs/superpowers/specs/2026-12-17-reproductor-design.md`
   (sin commit mientras no lo pidas).
2. Hacer el plan de implementación (`superpowers:writing-plans`) y ejecutarlo.

## Verificación
- `pnpm vitest run` y `pnpm build` sin errores.
- `pnpm astro dev --background` y, en el navegador: play/pausa, saltos, velocidad,
  volumen, clic en la barra, abrir y cerrar pines, comprobar que no se abren solos,
  seguir y pulsar la transcripción, plegar el panel sin que se corte el audio.
- Comparar la pantalla con `image.png`.
