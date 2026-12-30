# Funcionalidades

Cómo **debe** funcionar (decidido el 2026-12-30). Lo que el código aún no cumple: [Código actual](#código-actual).

## Objetivo

- Escuchar *No es el fin del mundo* viendo sus referencias
- Conectar episodios entre sí → grafo
- Uso: primero personal, luego web pública

**Primera versión**

- Sí: episodios anteriores, promesas
- Obras: solo anotadas, sin enlace
- No: búsquedas en internet

## Dónde corre

| Sitio | Qué hace |
|---|---|
| **Servidor** (hoy, mi PC) | web, API, orquestador, SSH al CESGA |
| **CESGA** | solo lo que necesita GPU |
| **Supabase** | datos, estados, inicio de sesión |
| **YouTube** | audio y vídeo |
| **RSS** (el de Spotify) | lista de episodios |

## Cadena

| # | Paso | Corre en | Se para si hay |
|---|---|---|---|
| 1 | Catálogo | servidor | episodio sin clasificar |
| 2 | Descargar audio | servidor | – |
| 3 | Transcribir (job) | CESGA | – |
| 4 | Reconocer voces | servidor | – |
| 5 | Proponer nombres (job), solo voces nuevas | CESGA | voz sin identificar |
| 6 | Extraer menciones (job) | CESGA | mención dudosa |
| 7 | Emparejar (job) | CESGA | emparejado dudoso |
| 8 | Terminado | – | – |

- Parada → se resuelve en el panel → continúa
- Para solo ese episodio, no los demás
- Cada paso se repite por separado
- Arranque: a mano; automático más adelante

## Componentes

### Catálogo

- **Hace:** leer RSS, leer canal de YouTube, cruzar ambos, clasificar
- **Entra solo:** numerado + tipo normal + ≥ 30 min + vídeo claro en YouTube
- **Pregunta:** especiales, sin número, cortos, sin vídeo, cruce dudoso
- **Resultado:** analizar / fuera / sin clasificar
- **No hace:** descargar audio

### Descarga de audio

- **Hace:** pista original en español
- **Guarda:** en el servidor, hasta tener la transcripción
- **Reintentos:** sin volver a YouTube
- **Bloqueo de YouTube:** esperar, seguir otro día

### Orquestador

- **Hace:** cola, estados, preparar lotes, enviar, recoger, reintentar
- **Lee:** órdenes del panel
- **No hace:** analizar, decidir nombres, decidir referencias

### Job: transcribir

- **Hace:** texto (Whisper), tiempos por palabra, separar voces (pyannote), huella por voz
- **Entrada:** audio, título, descripción
- **Salida:** turnos con `SPEAKER_XX`, huellas
- **No hace:** poner nombres

### Reconocer voces

- **Hace:** comparar huellas con voces conocidas
- **Sin GPU:** repetible al momento
- **Voz conocida:** manda la huella, se confirma sola
- **Voz nueva:** pasa a proponer nombres
- **Aprende de:** solo voces revisadas a mano

### Job: proponer nombres

- **Hace:** sugerir nombre a voces nuevas (Qwen)
- **Entrada:** descripción, presentación, despedida, frases sueltas
- **Salida:** nombre + motivo
- **No hace:** confirmar, corregir a la huella

### Job: extraer menciones

- **Hace:** detectar episodios, promesas y obras; verificar cada una (Qwen)
- **Salida:** cita, segundo, tipo, tema, contexto
- **Resultado:** clara / dudosa / descartada
- **No hace:** decidir a qué episodio apunta

### Job: emparejar

- **Hace:** mención → episodio del catálogo (búsqueda + Qwen)
- **Entrada:** mención **con su contexto**, no la frase suelta
- **Coincide mucho con uno:** emparejada
- **Duda:** a mano
- **Promesas:** ver [Promesas](#promesas)

### Promesas

- **Se guardan todas:** cumplidas y sin cumplir
- **Cumplida:** enlazada al episodio que la cumple
- **Abierta:** sin episodio todavía; no para la cadena
- **Episodios viejos:** muchas ya cumplidas → comparar con los episodios posteriores ya publicados
- **Episodio nuevo:** comparar con todas las promesas abiertas
- **Duda:** a mano, en el panel

### Base de datos

- **Guarda:** episodios, transcripciones, personas, huellas, referencias, obras, trabajos
- **Es:** única fuente del estado
- **Lo revisado a mano:** nunca se sobrescribe

### API

- **Hace:** único acceso de la web a los datos
- **Pública:** solo episodios terminados
- **Privada:** panel, con cuenta

### Panel de administración

- **Acceso:** misma web, ruta privada, solo mi usuario
- **Ver:**
  - estado de cada episodio, paso actual
  - dudas pendientes, errores
- **Resolver:**
  - episodio: analizar / fuera
  - cruce RSS–YouTube
  - voz: escuchar fragmento, poner nombre, «no es nadie»
  - mención: confirmar / descartar
  - emparejado: elegir episodio / ninguno
  - promesa: cumplida (elegir episodio) / abierta
- **Ordenar:** continuar, reintentar, repetir un paso
- **Corregir terminados:** cambia el dato al momento; repetir pasos, opcional
- **No hace:** ejecutar jobs (los lanza el orquestador)

### Reproductor

- **Muestra:** solo episodios terminados
- **Audio:** YouTube, controles propios, barra continua
- **Transcripción:** con nombres, sigue al audio
- **Referencias:** en su segundo, enlazan al episodio
- **No hace:** correcciones

### Grafo

- Lo último
- Episodios conectados por referencias

## Código actual

| Decidido | Hoy |
|---|---|
| Catálogo = RSS + YouTube | solo YouTube; el RSS va a un JSON que nadie lee |
| Clasificar episodios | filtro único: ≥ 30 min |
| Audio hasta transcribir | se borra al subirlo al CESGA |
| Voces fuera de la GPU | dentro de `analizar.py` |
| Manda la huella | manda Qwen si no coinciden |
| Solo enseñan las voces revisadas | también las confirmadas solas |
| Nombres, extraer y emparejar separados | un solo job, `analizar.py` |
| Paradas por dudas | no hay: avanza y marca `dudosa` |
| Emparejar con contexto | cita, tema y título, sin contexto |
| Promesas: volver a comparar | solo al analizar el episodio |
| Obras sin buscar en internet | `resolver.py` busca enlaces; está en el ciclo |
| Reintentar cualquier paso | solo el análisis (`reanalizar`) |
| Panel | solo voces, por terminal (`voces`) |
| API | no existe |
| Reproductor con datos reales | JSON de ejemplo |

**Demasiadas funciones juntas**

- `analizar.py`: voces, nombres, extracción, verificación, emparejado, enlaces
- `pasos.py`: canal, metadatos, cola, lotes, guardado, regla de confirmación
- `similitud.py`: voces, búsqueda de episodios, localizar citas

## Por decidir

- Obras: cómo buscarlas en internet (¿job con IA?)
- Corregir el texto de la transcripción desde el panel
- Ejecutor local (`lote.sh`): mantener o quitar
- Cuándo pasar a automático
- Grafo: 2D o 3D

## Preguntas pendientes

Sin responder a 2026-12-30.

1. **¿Cuándo algo es «dudoso»?**
   - La confianza de Qwen no sirve: 3 de sus 4 nombres mal puestos llevaban un 1,0
   - Propuesta: señales medibles (ventaja del primer candidato sobre el segundo, dos pasadas que coincidan)
   - Probar con los episodios ya analizados
2. **¿Una obra dudosa para el episodio?**
   - Propuesta: no; en la primera versión solo se anotan
3. **¿En qué servidor irá?**
   - YouTube suele bloquear descargas desde la nube
   - Posible: web en el servidor, descarga de audio en mi PC

**Deducido, por confirmar**

- Una parada detiene solo ese episodio
- Sin voces nuevas, se salta el job de nombres
- Una promesa abierta no para el episodio

**Después:** planear cómo repartir el código
