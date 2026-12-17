# Reproductor de NFMVisual Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pantalla del reproductor de un episodio, según `image.png`, con pines de referencias y transcripción.

**Architecture:** Astro sirve una sola página que monta un componente Svelte en el navegador. `Player.svelte` guarda el estado, pregunta el segundo actual a YouTube cada 250 ms y lo reparte; los cálculos son funciones puras en `src/lib`.

**Tech Stack:** Astro 7, Svelte 5 (`@astrojs/svelte`), TypeScript, Vitest, YouTube IFrame API, pnpm.

**Spec:** `docs/superpowers/specs/2026-12-17-reproductor-design.md`

## Global Constraints

- Todo dentro de `frontend/`; Node `>=22.23.4`; gestor `pnpm`.
- **Sin commits** mientras el usuario no los pida.
- Textos de la interfaz en español; `<html lang="es">`.
- Vídeo `CVFH-x7XZoM`, título `La BATALLA por liderar el Partido Demócrata`.
- Transcripción y referencias inventadas, con un aviso visible "Datos de ejemplo". Hablantes `SPEAKER_00`, `SPEAKER_01`, `SPEAKER_02`, sin nombres de personas reales.
- El globo nunca se abre solo. No hay capítulos: la barra es continua.
- Salto 10 s. Velocidades `1, 1.25, 1.5, 2`.
- Colores azul y gris de `image.png`. Solo escritorio. No reutilizar el diseño del prototipo anterior.
- Servidor de desarrollo: `pnpm astro dev --background`; pararlo con `pnpm astro dev stop`.

## Review Focus

1. La duración aún es 0 mientras carga el vídeo: pines y progreso en 0, sin `NaN`.
2. Pin al principio o al final: el globo no se sale del panel.
3. YouTube no carga (sin red, bloqueador): mensaje visible, no botones que no hacen nada.
4. El usuario desplaza la transcripción a mano: no se le arrastra de vuelta durante 5 s.
5. Dos referencias muy juntas: los dos pines se pueden pulsar.

---

### Task 1: Base y cálculos

**Files:**
- Modify: `frontend/package.json`, `frontend/astro.config.mjs` (vía `pnpm astro add svelte --yes`; `pnpm add -D vitest`; script `"test": "vitest run"`)
- Create: `frontend/src/lib/types.ts`, `frontend/src/lib/time.ts`, `frontend/src/data/episode.json`
- Test: `frontend/src/lib/time.test.ts`

**Interfaces (Produces):**
- `types.ts`: `ReferenceType = 'episodio' | 'libro' | 'articulo'`; `Reference { t: number; type: ReferenceType; title: string; url?: string }`; `Segment { start: number; end: number; speaker: string; text: string }`; `Episode { videoId: string; title: string; references: Reference[]; transcript: Segment[] }`
- `formatTime(s: number): string`
- `percent(t: number, duration: number): number` (0 a 100)
- `activeSegment(transcript: Segment[], t: number): number` (última frase con `start <= t`, o -1)
- `isLit(refT: number, t: number): boolean` (encendido 15 s desde `refT`)
- `bubbleLayout(pinPct: number, barWidth: number, bubbleWidth: number): { left: number; tail: number }` (px; `tail` relativo al globo)
- `shouldFollow(lastUserScroll: number | null, now: number): boolean` (ms)
- `pinRows(references: Reference[], duration: number, barWidth: number): number[]` (fila de cada pin; baja de fila si queda a menos de 24 px del anterior de esa fila)

- [ ] **Step 1: Instalar** Svelte y Vitest con los comandos de Files.
- [ ] **Step 2: Escribir las pruebas**

```ts
expect(formatTime(5)).toBe('0:05');
expect(formatTime(7108)).toBe('1:58:28');
expect(percent(30, 0)).toBe(0);
expect(percent(50, 200)).toBe(25);
expect(percent(300, 200)).toBe(100);
const tr = [{start:0,end:4,speaker:'SPEAKER_00',text:'a'},{start:6,end:9,speaker:'SPEAKER_01',text:'b'}];
expect(activeSegment(tr, 5)).toBe(0);
expect(activeSegment(tr, 6)).toBe(1);
expect(activeSegment([], 6)).toBe(-1);
expect([isLit(30,29.9), isLit(30,30), isLit(30,44.9), isLit(30,45)]).toEqual([false,true,true,false]);
expect(bubbleLayout(0, 800, 600)).toEqual({ left: 0, tail: 0 });
expect(bubbleLayout(100, 800, 600)).toEqual({ left: 200, tail: 600 });
expect(bubbleLayout(50, 800, 600)).toEqual({ left: 100, tail: 300 });
expect(shouldFollow(null, 1000)).toBe(true);
expect(shouldFollow(1000, 5999)).toBe(false);
expect(shouldFollow(1000, 6000)).toBe(true);
const refs = [100,101,500].map(t => ({t, type:'libro' as const, title:'x'}));
expect(pinRows(refs, 1000, 800)).toEqual([0,1,0]);
expect(pinRows(refs, 0, 800)).toEqual([0,1,2]);
```

- [ ] **Step 3:** `pnpm test` → FAIL (no existe `./time`).
- [ ] **Step 4:** Implementar `types.ts` y `time.ts`.
- [ ] **Step 5:** `pnpm test` → PASS.
- [ ] **Step 6: Escribir `episode.json`** (`Episode`): 6 referencias con los tres tipos, ordenadas por `t`, incluidas `t=30`, dos separadas 20 s y una en `t=7090`; unas 20 frases en los primeros 4 minutos con tres hablantes.

### Task 2: Vídeo y controles

**Files:**
- Create: `frontend/src/lib/youtube.ts`, `frontend/src/components/Player.svelte`, `frontend/src/components/Controls.svelte`
- Modify: `frontend/src/pages/index.astro`
- Test: `frontend/src/lib/youtube.test.ts`

**Interfaces:**
- Consumes: `Episode`, `formatTime`.
- Produces:
  - `loadIframeApi(win: Window, timeoutMs = 10000): Promise<any>` (devuelve `YT`; rechaza si no llega)
  - `createPlayer(el: HTMLElement, videoId: string, on: { ready(duration: number): void; playing(value: boolean): void; error(): void }): Promise<YouTubeControls>`
  - `YouTubeControls { play(): void; pause(): void; seek(s: number): void; setVolume(v: number): void; setMuted(m: boolean): void; setRate(r: number): void; currentTime(): number; destroy(): void }`
  - `Player.svelte` tiene el estado `time`, `duration`, `playing`, `ready`, `failed` y `seek(s: number)`, que limita a `[0, duration]`.
  - `Controls.svelte` props: `title, playing, ready, time, duration, volume, muted, rate, onToggle, onSkip(delta: number), onVolume(v: number), onMute, onRate`

- [ ] **Step 1: Prueba**

```ts
vi.useFakeTimers();
const win = { document: { createElement: () => ({}), head: { append() {} } } } as unknown as Window;
const result = expect(loadIframeApi(win, 100)).rejects.toThrow();
await vi.advanceTimersByTimeAsync(100);
await result;
```

- [ ] **Step 2:** `pnpm test` → FAIL.
- [ ] **Step 3:** Implementar `youtube.ts` (script `https://www.youtube.com/iframe_api`, `onYouTubeIframeAPIReady`, `controls: 0`).
- [ ] **Step 4:** `pnpm test` → PASS.
- [ ] **Step 5:** `index.astro`: `<Player client:only="svelte" />`, `<html lang="es">`, título de la página el del proyecto (`NFMVisual`).
- [ ] **Step 6:** `Player.svelte` y `Controls.svelte`: dos columnas como `image.png`; la barra azul con título, `↺ ▶ ↻`, tiempo, altavoz (silencia y muestra el deslizador) y botón `x1` que recorre las velocidades. Botones desactivados hasta `ready`; si `failed`, mensaje "No se pudo cargar el vídeo de YouTube". El vídeo vive en el panel derecho.
- [ ] **Step 7:** `pnpm build` sin errores; en el navegador, play, pausa, saltos, volumen y velocidad funcionan.

### Task 3: Barra de progreso, pines y globo

**Files:**
- Create: `frontend/src/components/ProgressBar.svelte`
- Modify: `frontend/src/components/Player.svelte`

**Interfaces:**
- Consumes: `percent`, `isLit`, `bubbleLayout`, `pinRows`, `formatTime`, `Reference`, `seek`.
- Produces: `ProgressBar` props `time, duration, references, onSeek(s: number)`.

- [ ] **Step 1:** Barra oscura continua con el avance; pulsar salta a ese punto y las flechas del teclado saltan 10 s.
- [ ] **Step 2:** Pines (botones con forma de gota, `aria-label` con tipo y título) en `percent(ref.t, duration)`, en la fila de `pinRows`, iluminados con `isLit`.
- [ ] **Step 3:** Globo gris bajo los pines, con la punta según `bubbleLayout`: tipo, título, minuto (botón que salta) y enlace si hay `url`. Solo cambia al pulsar un pin; pulsar el mismo lo cierra.
- [ ] **Step 4:** En el navegador: pines de `t=30`, `t=7090` y los dos juntos se abren dentro del panel; al pasar por `t=30` el pin se ilumina y no se abre.

### Task 4: Panel derecho y transcripción

**Files:**
- Create: `frontend/src/components/Sidebar.svelte`, `frontend/src/components/Transcript.svelte`
- Modify: `frontend/src/components/Player.svelte`

**Interfaces:**
- Consumes: `activeSegment`, `shouldFollow`, `formatTime`, `Segment`, `seek`.
- Produces: `Transcript` props `segments, time, onSeek(s: number)`; `Sidebar` recibe el vídeo y la transcripción como contenido.

- [ ] **Step 1:** `Sidebar` con botón `>` / `<`. Al plegar, el contenido se aparta con CSS, **sin desmontar** el `iframe` (nada de `{#if}` alrededor).
- [ ] **Step 2:** `Transcript`: minuto, hablante y texto; frase activa resaltada y a la vista salvo que `shouldFollow` sea falso; pulsar una frase salta. Aviso "Datos de ejemplo".
- [ ] **Step 3:** En el navegador: plegar no corta el audio; desplazar a mano no se revierte antes de 5 s.

### Task 5: Cierre

**Files:**
- Modify: `CLAUDE.md`

- [ ] **Step 1:** En `CLAUDE.md`, quitar "Marcas de tiempo por capítulo, sacadas de los metadatos del vídeo" y anotar que los vídeos no traen capítulos y que el frontend usa Svelte.
- [ ] **Step 2:** `pnpm test` y `pnpm build` → sin errores.
- [ ] **Step 3:** Recorrer la sección Verificación del spec y comparar la pantalla con `image.png`.
