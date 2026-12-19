# Continuar en otro PC

Estado a 2026-12-19, rama `reproductor`. Recoge lo decidido sobre la base de
datos y el pipeline. La intención del proyecto está en `CLAUDE.md`.

## Siguiente paso

Está propuesta, y pendiente de que el usuario la apruebe, una prueba con **un solo
episodio** en el CESGA: preparar el entorno en `$STORE`, escribir el script del job
y lanzarlo en la partición `viz`. Hay que medir:

- cuánto tarda un episodio en una T4;
- si cabe en 16 GB (quizá bajando el `batch_size`, ahora 24);
- si los nodos de `viz` tienen internet.

El orquestador se programa después, con esos datos. `sincronizar` no depende de la
prueba y se puede hacer antes.

## Preparar el PC nuevo

1. Clonar el repositorio y cambiar a la rama `reproductor`.
2. Frontend: Node >= 22.23.4; en `frontend/`, `npm install` y `npm run dev`.
3. Supabase: `.mcp.json` ya apunta al proyecto. En Claude Code, `/mcp` e iniciar
   sesión en `supabase`.
4. Skills de Supabase: están en `.claude/skills/`. Si faltan:
   `npx skills add supabase/agent-skills --agent claude-code --skill '*' --yes`
5. SSH al CESGA: crear una clave nueva en ese PC y autorizarla en el cluster, o
   copiar la actual por un medio seguro. Después, en `~/.ssh/config`:

   ```
   Host cesga
       HostName ft3.cesga.es
       User <usuario del CESGA>
       IdentityFile ~/.ssh/id_ed25519_cesga
   ```

   Comprobar con `ssh -o BatchMode=yes cesga hostname`.

Ni claves ni tokens van en el repositorio. La memoria de Claude Code tampoco viaja:
lo relevante está en este documento.

## Base de datos (Supabase)

Ya aplicado. Las migraciones están en `supabase/migrations/`; no hay que volver a
aplicarlas en ese proyecto.

- `episodios`: `numero`, `titulo`, `youtube_id` (único), `transcripcion_ruta`.
- `referencias`: `episodio_id`, `segundo`, `episodio_citado_id` (puede ser nulo, para
  episodios anunciados que aún no existen), `mencion`, `estado` (`dudosa` o
  `confirmada`).
- Bucket privado `transcripciones` en Storage, para los JSON.

Las tablas y el bucket están vacíos.

Decisiones:

- **La transcripción es un JSON en Storage, no filas.** Ya viene estructurada y la web
  la lee entera. Solo compensaría pasarla a tablas para buscar en todos los
  episodios o corregir el texto desde la web.
- **Las referencias apuntan al segundo del audio**, así no dependen de cómo se guarde
  la transcripción.
- **Todo pasa por una API propia.** No hay lectura pública: RLS activado, sin
  políticas y sin permisos para `anon` ni `authenticated`. El aviso
  `rls_enabled_no_policy` es el esperado.
- La clave secreta se queda en el servidor (en Astro, sin prefijo `PUBLIC_`). Como se
  salta RLS, **la API tiene que filtrar `estado = 'confirmada'`**.

## Pipeline (diseño, sin programar)

Se ejecuta separado de la API y es asíncrono: los modelos corren como jobs de Slurm
en el CESGA. Un orquestador ligero, lanzado por `cron`, hace tres cosas sin quedarse
esperando:

1. `sincronizar`: lee la lista de vídeos del canal con `yt-dlp`, sin descargarlos, e
   inserta los que falten. La primera vez, los 300.
2. `enviar`: descarga los audios, los pasa a WAV mono de 16 kHz, los copia a
   `$LUSTRE` y lanza **un job con un lote de episodios**.
3. `recoger`: consulta los jobs, trae los JSON que haya, los sube a Storage y rellena
   `transcripcion_ruta`. Los que falten vuelven a pendientes.

El job carga los modelos una vez, guarda cada JSON al terminarlo y deja de empezar
episodios cuando se acerca al límite de tiempo. El cluster no recibe claves de
Supabase ni descarga de YouTube.

Hace falta una tabla `trabajos`, aún sin crear: episodio, tipo, estado, id de Slurm
(compartido por todo el lote), error y fechas. La detección de referencias sería otro
tipo de trabajo, para poder repetirla sin volver a transcribir.

De `backend/transcription/main.py`, la descarga pasa al orquestador y la transcripción
y diarización quedan como script del job. Dos cosas a tener en cuenta:

- La alineación está comentada. Sin ella no hay tiempos por palabra, y un segmento con
  dos hablantes se asigna entero a uno. Conviene activarla antes de procesar los 300.
- `SPEAKER_00` no es la misma persona en todos los episodios: hay que asignar los
  nombres en cada uno.

## CESGA

Comprobado el 2026-12-19 con consultas y `sbatch --test-only`. No se ha enviado
ningún job ni se ha instalado nada.

- Cuenta educativa (`xuedu`). Las A100 se rechazan: `Invalid qos specification`.
- Las T4 de la partición `viz` se aceptan:
  `-p viz --gres=gpu:t4:1 -c 8 --mem=32G -t 08:00:00`
- Límites de `viz`: 8 h por job, 1 GPU a la vez y 2 jobs como máximo entre activos y
  en cola. Por eso se envían lotes y no un job por episodio.
- Espacio: `$STORE` 500 GB (entorno y modelos), `$LUSTRE` 200 GB (audios), `$HOME`
  20 GB con 8,6 usados.
- El `python3` por defecto es 3.7.8; hay módulos más nuevos, además de `cuda`,
  `ffmpeg`, `pytorch` y `apptainer`.
- Los modelos se descargan de antemano. PyAnnote necesita un token de Hugging Face
  con las condiciones aceptadas, guardado por el usuario en el cluster.

## Por decidir

- Dónde vive la API: endpoints de Astro o Edge Functions de Supabase.
- Si `referencias` admite también libros y artículos. El reproductor ya los contempla
  en `frontend/src/lib/types.ts`; harían falta `tipo`, `titulo` y `url`.
- Dónde corre el orquestador: este PC o un servidor pequeño.

## Frontend

El primer prototipo (2026-12-16: estética de carta de navegación, fondo azul pálido,
referencias en magenta) no gustó. No reutilizar ese diseño; antes de construir, preguntar
y enseñar opciones visuales.
