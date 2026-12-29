# Continuar

Estado a 2026-12-24, rama `reproductor`. La intención del proyecto está en `CLAUDE.md`.

## Siguiente paso

El pipeline funciona de principio a fin en el CESGA: un episodio nuevo
(`eI2hJ16zOt0`, 86 min) se transcribió, se analizó, se guardó en Supabase y se
resolvieron sus obras (ver «Prueba en el CESGA»). Lo siguiente:

1. **Recoger el lote `20261224-190941`** (`eI2hJ16zOt0`, `YZ_M_1F78Cg`, `Ef_shXFgbbM`
   y `lRMXRu3aGlg`). Terminó bien el 2026-12-24 y sigue en `$LUSTRE`: falta `recoger`.
2. **Revisar a mano** las voces de esos episodios con `voces`: sin huellas confirmadas
   todo sale por contexto y queda `dudosa`. Los nombres
   que Qwen puso mal, y otros fallos por arreglar, están en `docs/fallos.md`. Con 15–20 episodios revisados, calibrar
   `VOICE_MATCH_THRESHOLD`, en `similitud.py` (ahora 0,7).
3. **Subir el tamaño del lote** (`NFM_LOTE`, ahora 1 para la prueba). En una T4 un
   episodio de 86 min tarda 7 min en transcribirse y unos 12 en analizarse: en un job
   de 8 h caben unos 40–60 episodios por etapa.
4. **Completar los metadatos** de los episodios: van 59 de 263 con fecha. YouTube
   corta tras unas pocas peticiones seguidas; el temporizador los completa poco a
   poco.
5. **Activar el temporizador** (ver «Orquestador»).

### Instalar el entorno en el CESGA

Hecho el 2026-12-24. Para repetirlo (o en otra cuenta):

1. **SSH.** En este PC, `ssh cesga` entra sin pedir nada, con la clave
   `~/.ssh/id_ed25519_cesga`. En otro PC, crear una clave sin contraseña, subirla
   con `ssh-copy-id usuario@ft3.cesga.es` y añadir a `~/.ssh/config`:

   ```
   Host cesga
       HostName ft3.cesga.es
       User <usuario del CESGA>
       IdentityFile ~/.ssh/id_ed25519_cesga
       IdentitiesOnly yes
   ```

   Comprobar con `ssh -o BatchMode=yes cesga hostname`.
2. **Subir código y modelos:** `bash backend/cesga/subir.sh`. Copia `cesga/` y
   `pipeline/` a `$STORE/nfm/codigo`, y los modelos de Whisper, pyannote y el
   alineador desde la caché de este PC. Así el cluster no necesita token de Hugging
   Face.
3. **Preparar el entorno:**
   `ssh cesga 'bash $STORE/nfm/codigo/backend/cesga/preparar_entorno.sh'`. Instala
   Python 3.12 y whisperx en `$STORE/nfm`, con las versiones de `uv.lock`
   (`backend/cesga/restricciones.txt`). Descarga `qwen3:14b` y
   `qwen3-embedding:0.6b` con el Ollama del módulo y comprueba que todo carga sin
   conexión. Tarda unos 10 minutos.
   - Todo va a `$STORE`, también la caché de uv y el Python. En `$HOME` (20 GB, 8,6
     usados) no se deja nada.
4. **Usar el CESGA:** en `.env`, `NFM_EJECUTOR=cesga`.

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
| Transcripción (job 1) | `backend/pipeline/transcribir.py` | probado en local y en el CESGA |
| Análisis (job 2) | `backend/pipeline/analizar.py`, `llm.py`, `similitud.py` | probado en el CESGA (versión `2026-12-24.1`) |
| Lote en este PC | `backend/pipeline/lote.sh` | sin probar de principio a fin |
| Jobs del CESGA | `backend/cesga/*` | probados; `job.sbatch` (2026-12-29) junta los dos de antes y falta probarlo en el cluster |
| Orquestador | `backend/orquestador/` | `enviar`, `recoger`, `reanalizar` y `resolver` probados con el CESGA; `sincronizar` funciona pero YouTube lo corta |
| Temporizador | `backend/orquestador/systemd/` | escrito, sin activar |

### Job 1: transcripción

- **Whisper large-v3-turbo**, con el título y la descripción como `initial_prompt`.
  Esa pista arregla nombres propios ("Orden Mundial", "Zohran"), y se comprobó que
  no se cuela como texto inventado.
- **Alineación activada.** Sin ella, un segmento con tres hablantes se asignaba
  entero a uno.
- **pyannote community-1** separa las voces.
- **Huella de voz:** una por hablante y episodio, de 256 dimensiones, sacada de un solo
  fragmento: la intervención más larga en que habla sola (sin solaparse con nadie),
  de hasta 30 s. Se guarda dónde empieza y acaba para escucharla. Quien no habla solo
  al menos 3 s se queda sin huella.
- Las palabras se agrupan en **turnos** de un solo hablante (como mucho 30 s, cortando
  al final de frase), con los tiempos de cada palabra.
- Carga los modelos una vez por lote y guarda cada episodio al terminarlo. Después
  borra el audio, y deja de empezar episodios si no le da tiempo antes del límite
  de Slurm.

### Job 2: análisis (Qwen3-14B en Ollama)

En el CESGA, cada job arranca su propio `ollama serve` en un puerto libre, con flash
attention y la caché KV a 8 bits. Qwen (10,3 GB) y el modelo de embeddings (1,4 GB)
caben juntos en la T4 (`NFM_EMBEDDINGS_GPU=1`). En una GPU de 12 GB, los embeddings
van a la CPU con tantos hilos como núcleos tenga el job.

1. **Nombres.**
   - Las huellas de voz proponen (ver «Huellas de voz»), comparando la del hablante con
     la biblioteca de cada persona confirmada en otros episodios (umbral 0,7,
     `VOICE_MATCH_THRESHOLD` en `similitud.py`).
   - **Pistas por código:** en la presentación y la despedida se buscan nombres en
     posición de vocativo («…, Lola, …», «Eduardo Saldaña, ¿qué tal?», «nos
     acompaña…») y quién habla justo después.
   - Qwen lee la descripción, los primeros 5 minutos, esas pistas y frases sueltas
     de quien no aparece al principio. Después llama a la herramienta
     `asignar_nombres` con todas las etiquetas. El prompt insiste en que quien
     pronuncia un nombre no es esa persona, y en que la sintonía no es nadie.
   - El script valida la llamada (etiquetas que existen y no repetidas) y la repite
     si no vale.
   - Un hablante se confirma solo si voz y contexto coinciden con confianza ≥ 0,75.
     Los primeros episodios, sin huellas aún, quedan como `dudosa`.
2. **Referencias**, en cuatro pasos:
   - **Extracción por ventanas:** fragmentos de unos 14.000 caracteres que se
     solapan, con salida JSON de esquema fijo. Encuentra bien las obras; se descarta
     lo que sale como «obra» sin tipo ni título, que es casi todo basura.
   - **Frases candidatas:** una búsqueda por patrones («hicimos uno de…», «ese
     capítulo del…», «las próximas semanas venimos con…») marca las posibles
     menciones a episodios propios, y Qwen solo las clasifica (episodio, promesa o
     ninguna). Sin esto, el modelo se saltaba la mitad de las menciones de pasada.
   - **Filtro de citas:** se descarta toda cita que no aparezca en la transcripción
     (al menos el 60 % de sus palabras, en orden), y el segundo se afina con los
     tiempos de las palabras.
   - **Verificación:** una segunda pasada revisa cada referencia con su contexto,
     primero razona y después decide. Sabe que «capítulo» es «episodio». Luego se
     quitan las repetidas, y el título y autor de una obra se toman de la descripción
     si aparece allí («La Iglesia ortodoxa - Kallistos Ware»).
3. **Emparejado.**
   - **Episodios:** se buscan candidatos combinando BM25 y embeddings, filtrados por
     fecha: una referencia apunta a episodios anteriores y una promesa a
     posteriores. Los episodios aún sin fecha cuentan como antiguos. Qwen razona y
     elige uno o ninguno; si la respuesta se corta, se repite pidiendo brevedad.
   - **Obras:** se comparan con los enlaces de la descripción.

### Orquestador

`python -m backend.orquestador {ciclo|sincronizar|enviar|recoger|resolver}`. `ciclo`
hace los cuatro pasos con un cerrojo para que no se solapen dos ejecuciones. Cada
paso se puede repetir sin romper nada: el estado está en la tabla `trabajos`.

`python -m backend.orquestador reanalizar ID...` repite el análisis de episodios ya
transcritos (tras cambiar el prompt o el modelo), sin volver a transcribir: manda un
lote solo de análisis con la transcripción guardada en Supabase.

**Lista completa de episodios** (`backend/orquestador/podcast.py`):
`python -m backend.orquestador episodios` lee el feed RSS del podcast
(`feeds.megaphone.fm/EOM2256929256`, el que usan Spotify y Apple) y guarda
`datos/episodios.json`: número, título, fecha, duración, tipo, guid y enlace. Es una
sola petición, sin bloqueos y sin base de datos. El 2026-12-24 trae 331 entradas
(312 episodios, 18 «EOM Explica» cortos que comparten la numeración y el tráiler),
todas con fecha y duración; del 1 al 329 solo falta el número 200, que es el
especial de los 200 episodios sin número en el título.

**Revisión a mano de las voces** (`backend/orquestador/voces.py`):

```
python -m backend.orquestador voces ID                     # las voces, con enlace a YouTube en ese segundo
python -m backend.orquestador voces ID SPEAKER_01 "Alba Leiva"
python -m backend.orquestador voces ID SPEAKER_02 -        # no es nadie: sintonía, público...
```

Lo asignado así queda con origen `manual`: el análisis no lo toca y entra en la
biblioteca de voces. El audio no se guarda: se escucha en YouTube.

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
  - Si se vuelve a transcribir un episodio, sus huellas se rehacen (otra
    diarización puede repartir las etiquetas de otra forma). Los asignados a mano
    pasan a la nueva voz que se parezca (≥ 0,7).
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
  - `episodios`, `transcripciones`, `personas`, `huellas`, `obras`;
  - `referencias`, de tipo `episodio`, `promesa` u `obra`;
  - `trabajos`.
- **Transcripciones:** una fila por episodio con la transcripción en una columna
  `json`. Comprimida ocupa unos 356 KB por episodio de 2 h, unos 94 MB para los 263.
  Se pasó de Storage a la base de datos para usar una sola credencial y guardarla en
  la misma transacción que huellas y referencias. El bucket `transcripciones` queda
  vacío y se puede borrar desde el panel.
- **Voces**, normalizadas en dos tablas desde el 2026-12-28:
  - `personas`: quién es (`nombre`).
  - `huellas`: una fila por voz y episodio (`persona_id`, `episodio_id`, `huella`, y
    `inicio` y `fin` del fragmento). `etiqueta` es el `SPEAKER_XX` de la transcripción.
    Corregir un nombre es cambiar `persona_id`, que es nulo mientras no se sepa.
  - Sustituyen a `hablantes` y `clips`.
- **Nombres:** tablas en plural, clave `id`, claves ajenas `<singular>_id`, fechas
  `<participio>_en`. Lo que se revisa a mano (`huellas`, `referencias`) lleva `estado`:
  `dudosa`, `confirmada` o `descartada`.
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

## Nombres y tests

- **Código en inglés** desde el 2026-12-29: variables, funciones y clases. Siguen en
  español, porque son contratos con lo ya guardado o con el modelo:
  - tablas, columnas y claves de los JSON (`episode["titulo"]`), incluidas las de los
    lotes sin recoger;
  - los prompts y los campos que rellena Qwen (`asignar_nombres`, `cita`, `motivo`...),
    porque cambiarlos puede cambiar sus respuestas;
  - los comandos, las opciones (`--hasta`, `--salida`), las variables `NFM_*`, los
    nombres de los módulos, los comentarios y los mensajes.
- **Tests del backend:** `.venv/bin/python -m pytest`. No usan red, GPU, Slurm ni la base
  de datos; `backend/tests/fake_ollama.py` hace de Qwen. No cubren Whisper ni pyannote.
- **Tests del frontend:** `pnpm test` en `frontend/`.
- **pytest** se instaló con `uv pip install` y no con `uv sync`, por el fallo de más abajo.

## Lo que se ha aprendido

- **Episodios:** son los vídeos de `@NFMpodcast/videos` de 30 minutos o más: 263 de
  393. Lo demás son cortes, explicativos y Shorts. La lista de reproducción del
  podcast no sirve, porque mezcla Shorts y le faltan episodios recientes.
- **Doblaje automático:** YouTube tiene doblajes al inglés, portugués y árabe, y a
  veces la pista por defecto es la inglesa. Se descarga la pista original en español
  (`AUDIO_FORMAT` en `youtube.py`), en opus a unos 50 kbps: unos 45 MB por cada
  2 h. Si la pista no es española, se rechaza.
- **Títulos en español:** YouTube traduce los títulos según quién pregunte; se piden
  en español (`lang=es`). Además, los títulos cambian entre consultas, porque hay
  pruebas A/B. `sincronizar` los actualiza.
- **Bloqueos de YouTube:** "Inicia sesión para confirmar que no eres un bot" aparece
  tras unas decenas de peticiones seguidas. El aviso llega traducido.
  - **Detección:** `youtube.YouTubeBlockedError` reconoce el texto en inglés y en español.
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

## Huellas de voz

- **Quién hace qué:** las huellas las saca el modelo de embeddings de pyannote
  (WeSpeaker ResNet34). Las compara código (similitud coseno, `similitud.py`); Qwen solo
  recibe la propuesta en texto («por la voz parece X (similitud 0,82)»).
- **Biblioteca de cada persona** (`pasos._build_voice_library`): sus huellas confirmadas, una por
  episodio. Se quitan las atípicas (mediana de parecido con las demás < 0,35), salvo
  las revisadas a mano, y si pasan de 30 se eligen las más variadas.
- **Puntuación:** el mejor parecido con la biblioteca de la persona. Una persona solo se
  asigna a un hablante, por orden, si supera el umbral y saca 0,05 a la segunda.
- **Largo del fragmento** (2026-12-28, 4 episodios, agrupando por voz): con trozos de
  8 s, la misma persona baja a 0,64 y personas distintas llegan a 0,59; juntando 24 s,
  0,79 y 0,60. Con un fragmento seguido de 30 s de `CVFH-x7XZoM`, una misma voz da
  0,86–0,88 con sus otros tres episodios y las demás ≤ 0,51.
- **Lo que se pierde** frente a los clips: ya no se detecta si pyannote juntó dos voces
  en una etiqueta. En los episodios medidos no pasó.

Medidas anteriores, con huella media y 5 clips por hablante:

- **Calibración local** (`CVFH-x7XZoM`, 118 min, diarización en la RTX 3060 en
  257 s, clips en 0,3 s):
  - mismo hablante, clip frente a su huella media: 0,88–0,93; clip frente a clip:
    0,72–0,88; coherencia de los tres participantes 0,85–0,88;
  - hablantes distintos del mismo episodio: ≤ 0,43;
  - hablantes distintos de episodios distintos (frente a `eI2hJ16zOt0`): ≤ 0,49;
  - una mezcla artificial de dos voces da coherencia 0,38.
- **Entre episodios** (los cuatro del lote `20261224-190941` en la T4 más el local;
  clips en 0,3 s por episodio): con la puntuación de arriba, una misma persona da
  **0,82–0,91** y personas distintas **como mucho 0,57**, sin contar la sintonía.
  Por eso el umbral es 0,7.

  | Persona | Episodios | Parecido entre ellos |
  |---|---|---|
  | Fernando Arancón | `Ef_shXFgbbM`, `YZ_M_1F78Cg` (directo), `lRMXRu3aGlg` (directo en el CSIC), `CVFH-x7XZoM` | 0,87–0,91 |
  | Eduardo Saldaña | `eI2hJ16zOt0`, `Ef_shXFgbbM`, `YZ_M_1F78Cg` | 0,82–0,89 |
  | Alba Leiva | `eI2hJ16zOt0`, `YZ_M_1F78Cg`, `lRMXRu3aGlg` | 0,87–0,91 |
  | Lola Ilina | `eI2hJ16zOt0`, `lRMXRu3aGlg` | 0,87 |

  Los negativos más altos: Jara Monter frente a Alba Leiva (0,49–0,57) e Ignacio
  Crespo frente a Eduardo Saldaña (0,50–0,56). Todos los hablantes de más de un
  minuto tienen coherencia 0,81–0,90: ninguna mezcla en estos episodios.

## Prueba en el CESGA (T4, 2026-12-24)

Episodio `eI2hJ16zOt0`, «Moscú vs Constantinopla» (2026-12-17, 86 min), lanzado con
el orquestador (`enviar`, `recoger`, `reanalizar`, `resolver`).

- **Transcripción:** 7 min. Carga del audio 14 s, Whisper 117 s, alineación 82 s y
  pyannote 204 s. Cuatro hablantes con huella y todas las palabras con tiempo. Fallos
  menores: a veces la primera palabra de un turno cae en el anterior, y algún
  nombre mal escrito.
- **Análisis:** 12 min (nombres 25 s, referencias 405 s, verificación 187 s,
  emparejado 77 s). Unos 80.000 tokens de entrada y 8.000 de salida.
- **Nombres:** 4 de 4. Lola y Eduardo Saldaña bien; la presentadora no se nombra
  en el audio y queda null, igual que la sintonía. La primera versión se equivocaba
  en 2 de 3: le ponía el nombre a quien lo pronunciaba.
- **Referencias**, frente a la lista hecha a mano:
  - Episodios anteriores, 5 de 5, todos emparejados con un episodio correcto o
    plausible:

    | Minuto | Mención | Emparejado |
    |---|---|---|
    | 3:42 y 25:32 | el de Serbia con Marc Casals | `krCo4ag-E8o` |
    | 4:49 | «hicimos uno de la Iglesia Católica» | `aXtJhRA6qEI` (Trump vs el Papa); también valdría `apCBwjxaLO4` (Vaticano) |
    | 35:30 | «el capítulo mítico de Rusia» | `MgPVqlI_h_k` |
    | 48:22 | el del Imperio Otomano | `0vBzMyOvH4E` |
    | 53:57 | el de Siria cuando cayó Asad | `-wZWAW0hcEc` |
    | 1:17:30 | «los capítulos que hemos hecho de Israel» (plural) | `DxJxzSEtrRs` |

  - Promesa: el repaso de 2026 y «El Mundo en 2027» (1:25:29), sin emparejar porque
    aún no están publicados.
  - Obras, 4: los libros de Kallistos Ware y Anne Applebaum, el documental «Rusia,
    una revolución conservadora» y la película «Cónclave».
  - Dudosas: «la santa mafia» de Maruja Mayo, y «ya lo hemos esbozado en algunos
    episodios» (vaga), emparejada con el de Grecia.
  - Fuera, como debe: la cuña de O2, el boletín de suscriptores y la petición de un
    oyente.
- **Resolver:** enlazó el libro de Kallistos Ware a Open Library. Para el de
  Applebaum encontró la edición inglesa, pero no la enlaza porque el título no se
  parece lo bastante.

**Fallos encontrados y corregidos en la prueba:**

- `bash -l` dentro de una sesión SSH al CESGA pierde el entorno (sin `/bin` en el
  `PATH`, sin `sbatch`): el ejecutor usa `bash -c`.
- Ollama es un módulo (`cesga/2020 ollama/0.12.9`) y hay que cargarlo sin comillas.
- `rsync` subía `backend/downloads` (1,3 GB de audios de prueba): ahora solo van
  `cesga/` y `pipeline/`.
- Embeddings en CPU dentro del job: Ollama lanza un hilo por núcleo de la máquina
  (64) aunque el job tenga 8, y se atascó. Ahora van a la GPU en el CESGA.
- `uv` dejaba su caché (7,4 GB) y el Python en `$HOME`: ahora van a `$STORE`.
- `resolver` fallaba con `jsonb || json`: falta un `::jsonb`.
- El modelo da la confianza sobre 10 o 100 a veces, y rellena con «ninguno» los
  campos vacíos: se normaliza.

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

- **Huellas de voz:** calibrar el umbral con fragmentos de 30 s y **revisar a mano** las
  primeras voces (ver «Siguiente paso»).
- **Panel de administración en la web** (más adelante): escuchar el fragmento y marcar
  de quién es cada voz dudosa, y confirmar o descartar las referencias dudosas. La base
  de datos ya lo permite (`estado`, `persona_id`); falta la API y el acceso con cuenta.
- **Completar los metadatos** de los 263 episodios: 59 con fecha el 2026-12-24.
  El feed RSS (`datos/episodios.json`) tiene fecha y duración de todos, pero los
  títulos no coinciden con los de YouTube («Moscú vs. Constantinopla: la guerra por
  la iglesia ortodoxa» frente a «La lucha de poder que divide a la Iglesia
  ortodoxa»): para cruzarlos habría que emparejar por fecha y duración. También trae
  episodios que no están en YouTube, útiles para el catálogo de referencias.
- **Evaluar más episodios.** Solo se ha medido uno en el CESGA; la referencia de
  `CVFH-x7XZoM` (más abajo) sirve para el segundo.
- **Promesas:** volver a comparar las promesas abiertas cuando entren episodios
  nuevos. Ahora solo se emparejan en el momento del análisis.
- **`resolver`:** las películas, series y documentales no se buscan en ningún sitio;
  los libros traducidos no se enlazan si el título cambia.
- **Velocidad del análisis:** la verificación tarda unos 10 s por referencia y la
  extracción por ventanas genera bastante basura. Si hace falta ir más rápido,
  limitar la extracción por ventanas a las obras.
- **Probar `qwen3.5:9b`** frente a `qwen3:14b`. El Ollama del CESGA (0.12.9)
  quizá no lo soporte.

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
6. **Frontend:** Node >= 22.23.4; en `frontend/`, `pnpm install` y `pnpm dev`.

Ni claves ni tokens van en el repositorio. La memoria de Claude Code tampoco viaja:
lo relevante está en este documento.

## CESGA

Comprobado el 2026-12-19 y el 2026-12-24.

- Cuenta educativa (`xuedu`). Las A100 se rechazan (`Invalid qos specification`);
  las T4 de la partición `viz` se aceptan:
  `-p viz --gres=gpu:t4:1 -c 8 --mem=32G -t 08:00:00`.
- Límites de `viz`: 8 h por job, 1 GPU a la vez y 2 jobs como máximo entre activos y
  en cola. Por eso se envían lotes y no un job por episodio.
- Nodos T4: 64 núcleos y 250–500 GB de RAM; unos tienen una T4 y otros dos. Driver
  580 (CUDA 13.0), así que vale el torch de CUDA 12.8. Los nodos tienen internet,
  aunque los jobs no lo usan (`HF_HUB_OFFLINE=1`).
- El curso enseña `srun -p viz --gres=gpu:t4:1 --cpus-per-task=16 --mem=64G
  --time=01:00:00 --pty bash`: una sesión interactiva que ocupa la GPU mientras está
  abierta. Solo para depurar; el pipeline usa `sbatch`.
- Espacio: `$STORE` 500 GB (entorno y modelos, unos 20 GB), `$LUSTRE` 200 GB (lotes,
  se borran al recogerlos), `$HOME` 20 GB con 8,6 usados.
- Hay 8,5 GB de modelos de Ollama de una prueba anterior del usuario en `~/ollama`.
  El pipeline no los usa: se pueden borrar para liberar `$HOME`.
- El `python3` por defecto es 3.7.8; `preparar_entorno.sh` instala su propio Python
  3.12 con uv.
- Ollama es un módulo: `module load cesga/2020 ollama/0.12.9`, con versiones desde
  la 0.3.12. Hay que cargarlo sin comillas, porque son dos módulos.
- `bash -l` dentro de una sesión SSH pierde el entorno del CESGA. Las órdenes
  remotas van con `bash -c`, que ya trae `module`, `$STORE` y Slurm.

## Por decidir

- Dónde vive la API: endpoints de Astro o Edge Functions de Supabase.
- El grafo: en 2D o en 3D.
- Si el orquestador se queda en este PC o pasa a uno siempre encendido. Desde
  servidores en la nube, YouTube suele bloquear las descargas.

## Frontend

El primer prototipo (2026-12-16: estética de carta de navegación, fondo azul pálido,
referencias en magenta) no gustó. No reutilizar ese diseño; antes de construir,
preguntar y enseñar opciones visuales.
