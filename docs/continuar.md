# Continuar

Estado a 2026-12-23, rama `reproductor`. La intención del proyecto está en `CLAUDE.md`.

## Siguiente paso: probar en el CESGA

Todo el pipeline está programado. En local (RTX 3060) se han probado la
transcripción, el nombrado de hablantes, la primera versión de la extracción de
referencias y el guardado en la base de datos. Lo que corre en el CESGA está
escrito pero sin probar, porque este PC aún no tiene acceso por SSH.

1. **SSH.** Crear una clave sin contraseña para este uso, autorizarla en el cluster
   y añadir a `~/.ssh/config`:

   ```
   Host cesga
       HostName ft3.cesga.es
       User <usuario del CESGA>
       IdentityFile ~/.ssh/id_ed25519_cesga
   ```

   Comprobar con `ssh -o BatchMode=yes cesga hostname`. Tiene que funcionar sin
   pedir nada, porque el orquestador lo usará desatendido.
2. **Entorno.** Copiar el repositorio y ejecutar en el nodo de login, una sola vez:
   `HF_TOKEN=... bash backend/cesga/preparar_entorno.sh`. Instala Python 3.12 y
   whisperx en `$STORE/nfm` y descarga los modelos. Ollama ya viene instalado en el
   CESGA; si es un módulo, definir `NFM_OLLAMA_MODULO`. Los modelos de Ollama van a
   `$STORE/nfm/ollama/modelos`. Si se descargaron antes en `~/.ollama`, ocupan unos
   9 GB de los 20 de `$HOME`.
3. **Un episodio.** En `.env`, `NFM_EJECUTOR=cesga` y `NFM_LOTE=1`. Después
   `python -m backend.orquestador enviar`, y `recoger` cuando acabe. Medir:
   - cuánto tarda en una T4 cada fase (los tiempos van en el JSON de salida);
   - si cabe en 16 GB;
   - qué se guarda en `hablantes` y `referencias`.
4. **Evaluar el análisis** sobre el episodio de referencia (ver «Referencia para
   evaluar»). La versión 2 del prompt no se ha llegado a medir. Si hay tiempo,
   comparar `qwen3:14b` con `qwen3.5:9b`; en Ollama local no se pudo, porque
   necesita una versión más nueva que la del sistema.
5. **Activar el temporizador** (ver «Orquestador») y revisar a mano los hablantes
   de los primeros 10–20 episodios: de ahí salen las huellas de voz.

## Cómo funciona

```
orquestador (este PC, cron de systemd)        GPU (CESGA por Slurm, o este PC)
  sincronizar: canal -> episodios + metadatos
  enviar: audio + lote.json + catalogo.json
          + voces.json --------------------->  job 1: transcribir.py
                                               job 2: analizar.py (tras el 1)
  recoger <----------- JSON -----------------
  resolver: obras -> El Orden Mundial / Open Library
            -> Supabase, todo como 'dudosa'   -> revisión a mano (aparte)
```

| Pieza | Fichero | Estado |
|---|---|---|
| Esquema de la base de datos | `supabase/migrations/20261223182509_esquema_pipeline.sql` | aplicado y comprobado |
| Transcripción (job 1) | `backend/pipeline/transcribir.py` | probado en local |
| Análisis (job 2) | `backend/pipeline/analizar.py`, `llm.py`, `similitud.py` | v1 probado; v2 sin medir |
| Lote en este PC | `backend/pipeline/lote.sh` | sin probar de principio a fin |
| Jobs del CESGA | `backend/cesga/*` | sin probar |
| Orquestador | `backend/orquestador/` | `sincronizar` y guardado probados; `enviar`, `recoger` y `resolver` sin probar de principio a fin |
| Temporizador | `backend/orquestador/systemd/` | escrito, sin activar |

### Job 1: transcripción

- **Whisper large-v3-turbo**, con el título y la descripción como `initial_prompt`.
  Esa pista arregla nombres propios ("Orden Mundial", "Zohran"), y se comprobó que
  no se cuela como texto inventado.
- **Alineación activada.** Sin ella, un segmento con tres hablantes se asignaba
  entero a uno.
- **pyannote community-1**, con una huella de voz de 256 dimensiones por hablante.
- Las palabras se agrupan en **turnos** de un solo hablante (como mucho 30 s, cortando
  al final de frase), con los tiempos de cada palabra.
- Carga los modelos una vez por lote y guarda cada episodio al terminarlo. Después
  borra el audio, y deja de empezar episodios si no le da tiempo antes del límite
  de Slurm.

### Job 2: análisis (Qwen3-14B en Ollama)

En el CESGA, cada job arranca su propio `ollama serve` en un puerto libre, con flash
attention y la caché KV a 8 bits.

1. **Nombres.**
   - Las huellas de voz proponen, comparando con las de personas confirmadas en
     otros episodios (umbral 0,6, `NFM_UMBRAL_VOZ`).
   - Qwen lee la descripción, los primeros 5 minutos y frases sueltas de quien no
     aparece al principio. Después llama a la herramienta `asignar_nombres` con
     todas las etiquetas.
   - El script valida la llamada (etiquetas que existen y no repetidas) y la repite
     si no vale.
   - Un hablante se confirma solo si voz y contexto coinciden con confianza ≥ 0,75.
     Los primeros episodios, sin huellas aún, quedan como `dudosa`.
2. **Referencias**, en tres pasos:
   - **Extracción:** ventanas de unos 14.000 caracteres que se solapan, con salida
     JSON de esquema fijo.
   - **Filtro de citas:** se descarta toda cita que no aparezca en la transcripción
     (al menos el 60 % de sus palabras, en orden), y el segundo se afina con los
     tiempos de las palabras.
   - **Verificación (v2):** una segunda pasada revisa cada referencia con su
     contexto, primero razona y después decide.
3. **Emparejado.**
   - **Episodios:** se buscan candidatos combinando BM25 y embeddings
     (`qwen3-embedding:0.6b`, en CPU para no echar a Qwen de la GPU), filtrados por
     fecha: una referencia apunta a episodios anteriores y una promesa a
     posteriores. Qwen razona y elige uno o ninguno.
   - **Obras:** se comparan con los enlaces de la descripción.

### Orquestador

`python -m backend.orquestador {ciclo|sincronizar|enviar|recoger|resolver}`. `ciclo`
hace los cuatro pasos con un cerrojo para que no se solapen dos ejecuciones. Cada
paso se puede repetir sin romper nada: el estado está en la tabla `trabajos`.

- **sincronizar:** lista el canal, inserta los episodios nuevos y completa sus
  metadatos (fecha, descripción, enlaces con su título) poco a poco. Va a 20 vídeos
  por ciclo, con 10–20 s entre uno y otro, porque YouTube bloquea si se va deprisa.
- **enviar:** si el ejecutor está libre, descarga el audio de un lote, prepara
  `lote.json`, `catalogo.json` y `voces.json`, y lo lanza.
  - En el CESGA son dos jobs encadenados con `afterany`; el límite de `viz` es de 2
    jobs, así que va un lote cada vez.
  - Con el ejecutor local, se lanza `lote.sh` en segundo plano.
- **recoger:** trae los JSON y los guarda.
  - Las referencias `dudosa` de un episodio se rehacen.
  - Las confirmadas o descartadas a mano se respetan, y lo mismo los hablantes con
    origen `manual`.
  - Lo que falla vuelve a `pendiente`; a los 3 intentos queda en `error`.
- **resolver:** busca las obras que no estaban en la descripción: artículos con la
  API de WordPress de El Orden Mundial y libros en Open Library. Solo enlaza si el
  título se parece de verdad; si no, deja los candidatos en `detalle`.

**Funcionamiento desatendido:**

```
mkdir -p ~/.config/systemd/user
cp backend/orquestador/systemd/nfm-ciclo.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now nfm-ciclo.timer
```

Se lanza cada 30 minutos. Notas:

- WSL tiene systemd activado, pero el temporizador solo corre mientras WSL está
  encendido.
- `KillMode=process` permite que un lote local siga cuando el ciclo termina.
- Configuración: `.env` (plantilla en `.env.example`).

## Base de datos (Supabase)

Esquema rehecho el 2026-12-23. El anterior estaba vacío.

- **Tablas:**
  - `episodios`, `transcripciones`, `personas`, `hablantes`, `obras`;
  - `referencias`, de tipo `episodio`, `promesa` u `obra`;
  - `trabajos`.
- **Transcripciones:** una fila por episodio con la transcripción en una columna
  `json`. Comprimida ocupa unos 356 KB por episodio de 2 h, unos 94 MB para los 263.
  Se pasó de Storage a la base de datos para usar una sola credencial y guardarla en
  la misma transacción que hablantes y referencias. El bucket `transcripciones` queda
  vacío y se puede borrar desde el panel.
- **Hablantes:** guardan `SPEAKER_XX`, y la persona va aparte. Corregir un nombre es
  cambiar una fila.
- **Promesas:** una promesa cumplida es una promesa con `episodio_citado_id`.
- **Acceso:**
  - RLS en todas las tablas, y nada para `anon` ni `authenticated`.
  - `service_role`, para la futura API, lee y escribe.
  - El orquestador usa el rol `pipeline`, que solo toca estas tablas.
- **Conexión de `pipeline`:** va por el pooler de sesión
  `aws-1-eu-west-2.pooler.supabase.com:5432`; la conexión directa es solo IPv6. Su
  contraseña está solo en `.env`, y en la base de datos se guardó como hash SCRAM.
  Para cambiarla: `alter role pipeline password '...'` y actualizar `.env`.
- **Tablas nuevas:** desde octubre de 2026 no se exponen solas a la API de datos.
  Hay que dar permisos explícitos.
- **La API del reproductor** tendrá que leer con `service_role`, que se salta RLS, y
  filtrar `estado = 'confirmada'`.

## Lo que se ha aprendido

- **Episodios:** son los vídeos de `@NFMpodcast/videos` de 30 minutos o más: 263 de
  393. Lo demás son cortes, explicativos y Shorts. La lista de reproducción del
  podcast no sirve, porque mezcla Shorts y le faltan episodios recientes.
- **Doblaje automático:** YouTube tiene doblajes al inglés, portugués y árabe, y a
  veces la pista por defecto es la inglesa. Se descarga la pista original en español
  (`FORMATO_AUDIO` en `youtube.py`), en opus a unos 50 kbps: unos 45 MB por cada
  2 h. Si la pista no es española, se rechaza.
- **Títulos en español:** YouTube traduce los títulos según quién pregunte; se piden
  en español (`lang=es`). Además, los títulos cambian entre consultas, porque hay
  pruebas A/B. `sincronizar` los actualiza.
- **Bloqueos de YouTube:** "Inicia sesión para confirmar que no eres un bot" aparece
  tras unas decenas de peticiones seguidas. El aviso llega traducido.
  - **Detección:** `youtube.Bloqueado` reconoce el texto en inglés y en español.
  - **Si se repite:** `NFM_YTDLP_COOKIES`.
- **deno:** yt-dlp lo necesita para resolver el reto de YouTube. El Node 20 de este PC
  no le vale. Está instalado en `~/.local/bin/deno`.
- **Embeddings:** "la sanidad" frente a "SISTEMA SANITARIO", o "Medicare", no
  comparten palabras, así que BM25 solo no encuentra el episodio. Por eso se usan
  embeddings.
- **`uv sync`:** borró una vez los ficheros de cudnn, curand, cusolver, nccl y nvtx
  del entorno, aunque dejó sus metadatos, y torch dejó de importar. Se arregla con
  `uv sync --reinstall-package nvidia-cudnn-cu12` (y los demás).
- **El Ollama del sistema** (0.18.3, en `/usr/local/bin`) no tiene flash attention
  ni la caché KV a 8 bits:
  - con contexto de 16k, carga Qwen3-14B con un 9 % en CPU y va lento;
  - no puede descargar `qwen3.5:9b`.

  Para usar el ejecutor local: actualizar Ollama (requiere sudo) o bajar a
  `NFM_LLM_CONTEXTO=12288`.

## Prueba local (RTX 3060, 12 GB)

**Whisper, en los 10 primeros minutos del episodio de ejemplo:**

| Modelo | Tiempo | Notas |
|---|---|---|
| medium | 14 s | "Soran Mamdani" |
| large-v3 | 60 s | se salta una frase real del audio |
| large-v3-turbo | 10 s | "Orde Mundial" |
| large-v3-turbo con pista | 11 s | "Orden Mundial" y "Zohran" bien |

**Un episodio de 2 h, de principio a fin:** 8 minutos.

- decodificar el audio: 54 s;
- Whisper: 130 s;
- alineación: 105 s;
- pyannote: 234 s.

El pico de VRAM fue de 10,6 GB. Sola, la diarización tarda 18 s por cada 10 minutos.

**Análisis v1 con Qwen3-14B:** 6 minutos.

- **Nombres:** los tres hablantes, bien.
- **Referencias:**
  - encontró 11 de las 13 citas claras;
  - 12 de sus 21 propuestas son buenas (57 %);
  - los falsos positivos son publicidad, una declaración, elecciones y una persona.
- **Emparejado de episodios:** 2 de 5 bien, uno mal y dos sin candidato.

La v2 (verificación, embeddings y elector que razona antes) ataca justo esos fallos,
pero no se llegó a medir.

## Referencia para evaluar

Episodio `CVFH-x7XZoM`, «La BATALLA por liderar el Partido Demócrata» (2026-11-09).
Se construyó leyendo la transcripción.

- **Episodios anteriores (5):**

  | Minuto | Mención | Episodio citado |
  |---|---|---|
  | 13:35 | trumpización del Partido Republicano | `tTLICiWXUS0` |
  | 16:42 | Obamacare / Medicare for All | `MbHA_AMpzZo` (sistema sanitario de EEUU) |
  | 30:09 | el episodio de la sanidad | `MbHA_AMpzZo` |
  | 33:50 | relación Estados Unidos–Israel | `WnZHvHuoevI` |
  | 56:25 | En la mente de Marco Rubio | `HWfWGQPB3Rk` |

- **Obras claras (8):**
  - «Cañones o mantequilla» en 1:20, 5:06, 16:22, 44:35, 1:44:39 y 1:57:38;
  - la pieza del New York Times sobre el voto (5:36);
  - el libro de Jaime Caro sobre sindicatos en Amazon y Starbucks (1:26:29).
- **Dudosas, que no cuentan ni a favor ni en contra:**
  - vídeos de Al Sayed (1:17:40);
  - vídeo de McConnell (1:35:01);
  - vídeo de Biden (1:35:13);
  - discursos de Talarico (1:49:04);
  - "vienen nuevos podcasts" (1:42:34).
- **No deben salir:**
  - las cuñas publicitarias (3:01 y 1:01:03–1:01:34, la de «Simulacro»);
  - la declaración de Talarico (43:28);
  - "ya lo anticipamos aquí" (48:20);
  - las elecciones francesas (1:20:51);
  - Golda Meir (1:31:24);
  - la broma de los libros de Mao y El capital (12:14).
- **Promesas:** no hay ninguna clara en este episodio.

## Pendiente

- **Probar en el CESGA** (ver «Siguiente paso»).
- **Completar los metadatos de los 263 episodios.** `sincronizar` iba por 48 el
  2026-12-23; con el temporizador se completan solos.
- **Medir la v2 del análisis** frente a la referencia, y ajustar los umbrales de
  confianza y de voz.
- **Revisar a mano los primeros hablantes,** para tener huellas. Hace falta una forma
  de revisar; la revisión va aparte.
- **Probar `resolver`** con referencias reales. La búsqueda de El Orden Mundial
  responde bien.
- **Promesas:** volver a comparar las promesas abiertas cuando entren episodios
  nuevos. Ahora solo se emparejan en el momento del análisis.

## Preparar un PC nuevo

1. Clonar el repositorio y cambiar a la rama `reproductor`.
2. **Python:** `uv sync`. Comprobar que `import torch` funciona y ver la nota sobre
   `uv sync` más arriba.
3. **deno** en el `PATH`, para yt-dlp.
4. **`.env`** a partir de `.env.example`. La contraseña de `pipeline` no está en el
   repositorio: copiar `.env` por un medio seguro o cambiarla con
   `alter role pipeline password ...`.
5. **Supabase:** `.mcp.json` ya apunta al proyecto. En Claude Code, `/mcp` e iniciar
   sesión. Las skills de Supabase están en `.claude/skills/`; si faltan:
   `npx skills add supabase/agent-skills --agent claude-code --skill '*' --yes`.
6. **Frontend:** Node >= 22.23.4; en `frontend/`, `npm install` y `npm run dev`.

Ni claves ni tokens van en el repositorio. La memoria de Claude Code tampoco viaja:
lo relevante está en este documento.

## CESGA

Comprobado el 2026-12-19 con consultas y `sbatch --test-only`. Todavía no se ha
enviado ningún job desde este repositorio.

- Cuenta educativa (`xuedu`). Las A100 se rechazan (`Invalid qos specification`);
  las T4 de la partición `viz` se aceptan:
  `-p viz --gres=gpu:t4:1 -c 8 --mem=32G -t 08:00:00`.
- Límites de `viz`: 8 h por job, 1 GPU a la vez y 2 jobs como máximo entre activos y
  en cola. Por eso se envían lotes y no un job por episodio.
- Espacio: `$STORE` 500 GB (entorno y modelos), `$LUSTRE` 200 GB (lotes), `$HOME`
  20 GB con 8,6 usados.
- El `python3` por defecto es 3.7.8; `preparar_entorno.sh` instala su propio Python
  3.12 con uv. Hay módulos de `cuda`, `ffmpeg`, `pytorch` y `apptainer`.
- Ollama viene instalado y el usuario ya probó a descargar y arrancar `qwen3:14b`.
- No se sabe si los nodos de `viz` tienen internet. Los jobs no lo necesitan: los
  modelos se descargan en el nodo de login y los jobs corren con `HF_HUB_OFFLINE=1`.
  pyannote necesita un token de Hugging Face con las condiciones aceptadas, solo al
  preparar el entorno.

## Por decidir

- Dónde vive la API: endpoints de Astro o Edge Functions de Supabase.
- El grafo: en 2D o en 3D.
- Si el orquestador se queda en este PC o pasa a uno siempre encendido. Desde
  servidores en la nube, YouTube suele bloquear las descargas.

## Frontend

El primer prototipo (2026-12-16: estética de carta de navegación, fondo azul pálido,
referencias en magenta) no gustó. No reutilizar ese diseño; antes de construir,
preguntar y enseñar opciones visuales.
