"""Job 2: pone nombre a los hablantes y extrae las referencias con un LLM local.

    python -m backend.pipeline.analizar LOTE [--modelo qwen3:14b]

Lee LOTE/lote.json, LOTE/catalogo.json, LOTE/voces.json y las transcripciones de
LOTE/salida/transcripciones/, y deja LOTE/salida/analisis/<youtube_id>.json.

1. Nombres: las huellas de voz proponen; Qwen lee la descripción y los primeros
   minutos, confirma o corrige y nombra a los que faltan llamando a la función
   `asignar_nombres`. El script valida la llamada antes de aplicarla.
2. Referencias: Qwen recorre la transcripción por ventanas y devuelve JSON con un
   esquema fijo; además clasifica las frases que una búsqueda por patrones marca
   como posibles menciones a episodios propios. Las citas que no aparecen en la
   transcripción se descartan y una segunda pasada verifica cada referencia.
3. Emparejado: cada mención de un episodio se busca en el catálogo (anteriores
   para referencias, posteriores para promesas) y Qwen elige entre los
   candidatos. Las obras se comparan con los enlaces de la descripción.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import traceback
from pathlib import Path

from .comun import Reloj, escribir_json, leer_json, log, mmss, normalizar
from .llm import Ollama
from .similitud import COHERENCIA_MIN, Buscador, localizar_cita, proponer_por_voz

VERSION_PROMPT = "2026-12-24.1"
MINUTOS_PRESENTACION = 5
VENTANA_CARACTERES = 14000
SOLAPE_CARACTERES = 1500
MIN_COINCIDENCIA_CITA = 0.6
# Medido en 5 episodios (estudio y dos directos): una misma persona da 0,82-0,91 y
# personas distintas como mucho 0,57.
UMBRAL_VOZ = float(os.environ.get("NFM_UMBRAL_VOZ", "0.7"))
TIPOS_OBRA = ["libro", "articulo", "podcast", "video", "pelicula", "serie", "informe", "otro", "ninguno"]
TITULOS_VACIOS = {"", "ninguno", "ninguna", "no aplica", "n/a", "?", "desconocido", "sin titulo"}


def confianza_01(valor) -> float:
    """El modelo a veces da la confianza sobre 10 o sobre 100."""
    try:
        x = float(valor)
    except (TypeError, ValueError):
        return 0.5
    if x > 1:
        x = x / 100 if x > 10 else x / 10
    return round(min(max(x, 0.0), 1.0), 3)


# ------------------------------------------------------------------ texto

def lineas_de(transcripcion: dict, nombres: dict[str, str | None]) -> list[dict]:
    return [
        {
            "turno": i,
            "inicio": t["inicio"],
            "texto": f"[{mmss(t['inicio'])}] {nombres.get(t['hablante']) or t['hablante']}: {t['texto']}",
        }
        for i, t in enumerate(transcripcion["turnos"])
    ]


def ventanas_de(lineas: list[dict]) -> list[list[dict]]:
    """Trocea en ventanas de ~VENTANA_CARACTERES que se solapan un poco."""
    ventanas, actual, tam = [], [], 0
    for ln in lineas:
        actual.append(ln)
        tam += len(ln["texto"]) + 1
        if tam >= VENTANA_CARACTERES:
            ventanas.append(actual)
            solape, t = [], 0
            for prev in reversed(actual):
                if t >= SOLAPE_CARACTERES:
                    break
                solape.insert(0, prev)
                t += len(prev["texto"]) + 1
            actual, tam = solape, t
    if actual and (not ventanas or actual[-1] is not ventanas[-1][-1]):
        ventanas.append(actual)
    return ventanas


def contexto_episodio(ep: dict) -> str:
    return (
        f"Episodio: «{ep['titulo']}» (publicado el {ep.get('publicado_en') or 'fecha desconocida'})\n"
        f"Descripción:\n{(ep.get('descripcion') or '').strip()[:1500]}"
    )


# ------------------------------------------------------------------ 1. nombres

SISTEMA_NOMBRES = """Identificas a los hablantes de un episodio del podcast «No es el fin del mundo», de El Orden Mundial.

La transcripción es automática: separa las voces y las etiqueta como SPEAKER_00, SPEAKER_01..., pero no sabe quién es quién, y a veces escribe mal los nombres propios.

Deduce el nombre de cada etiqueta por el contexto:
- Quién presenta el programa y da paso a los demás.
- A quién se dirigen por su nombre justo antes de que hable.
- Quién se presenta a sí mismo o es presentado.
- Los participantes que nombra la descripción del episodio.

MUY IMPORTANTE: quien pronuncia un nombre para presentar, saludar o dar las gracias a alguien NO es esa persona. Esa persona es quien habla justo después. Por ejemplo:
  [01:08] SPEAKER_01: y nos acompaña Ana López, ¿qué tal?
  [01:12] SPEAKER_02: Muy bien, encantada.
Aquí SPEAKER_02 es Ana López, y SPEAKER_01 es quien presenta (no Ana López). Si nadie nombra a quien presenta, su nombre es null: no le pongas el nombre de otra persona.

Te doy además unas pistas sacadas automáticamente: quién se dirige a quién por su nombre y quién habla después. Pueden incluir lugares o personajes que no son participantes: ignóralos.

La voz que solo dice la sintonía, las cortinillas o los anuncios del programa («No es el fin del mundo, un podcast de El Orden Mundial») no es una persona: nombre null.

Las propuestas por huella de voz vienen de personas ya identificadas en otros episodios: confírmalas salvo que el contexto las contradiga claramente.

Usa el nombre completo tal como aparece en la descripción, en la lista de personas conocidas o en la presentación. Cada persona va en una sola etiqueta. Si no hay pistas suficientes para una etiqueta, pon nombre null: es mejor null que un nombre equivocado.

Responde llamando una sola vez a la función asignar_nombres con todas las etiquetas."""

# Nombres en posición de vocativo ("..., Lola, ...", "Eduardo Saldaña, ¿qué tal?"). Las
# palabras que empiezan frase no cuentan: ahí la mayúscula no dice nada.
NOMBRE_PROPIO = re.compile(r"[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)?")
NO_NOMBRES = {"No", "El", "La", "Los", "Las", "Un", "Una", "Orden", "Mundial", "Fin", "Mundo", "Pero", "Bueno",
              "Pues", "Sí", "Vale", "Claro", "Hola", "Gracias", "Spotify", "Youtube", "YouTube"}


PRESENTA = re.compile(r"(acompañan?|con nosotr[oa]s|bienvenid[oa]s?|gracias|saludamos a|presentamos a|tenemos a)$", re.I)


def nombres_vocativos(texto: str) -> list[tuple[str, int]]:
    """Nombres propios en posición de vocativo, con su posición en el texto:
    ", Lola," / ", Edu." / "Eduardo Saldaña, ¿qué tal?" / "nos acompaña Ana López" /
    "Lola y Lina, ¿qué tal?". Las enumeraciones de lugares se cuelan a veces."""
    candidatos = []
    for m in NOMBRE_PROPIO.finditer(texto):
        antes, despues = texto[: m.start()].rstrip(), texto[m.end():].lstrip()
        if not antes or antes[-1] in ".?!¿¡" or m.group(0).split()[0] in NO_NOMBRES:
            continue
        entre_comas = antes.endswith(",") and (not despues or despues[0] in ",.?!")
        pregunta = despues.startswith("?") or re.match(r",\s*¿", despues) is not None
        presentado = PRESENTA.search(antes) is not None
        candidatos.append((m.group(0), m.start(), entre_comas or pregunta or presentado, despues))
    encontrados = []
    for k, (nombre, pos, vale, despues) in enumerate(candidatos):
        # "Lola y Lina, ¿qué tal?": el primero vale si el segundo vale.
        if not vale and k + 1 < len(candidatos) and candidatos[k + 1][2] \
                and re.match(r"y\s+" + re.escape(candidatos[k + 1][0]), despues):
            vale = True
        if vale:
            encontrados.append((nombre, pos))
    return encontrados


def pistas_nombres(trans: dict, minutos_final: float = 4) -> list[str]:
    """Quién se dirige a quién por su nombre, al principio y al final del episodio
    (presentaciones y despedidas), y quién habla justo después."""
    turnos = trans["turnos"]
    if not turnos:
        return []
    fin = turnos[-1]["fin"]
    pistas = []
    for i, t in enumerate(turnos):
        if MINUTOS_PRESENTACION * 60 <= t["inicio"] < fin - minutos_final * 60:
            continue
        siguiente = turnos[i + 1] if i + 1 < len(turnos) else None
        vistos = set()
        for nombre, pos in nombres_vocativos(t["texto"]):
            if nombre in vistos:
                continue
            vistos.add(nombre)
            pista = f"- [{mmss(t['inicio'])}] {t['hablante']} se dirige a «{nombre}»"
            # Solo si el nombre va al final del turno y el otro contesta enseguida.
            if (siguiente and siguiente["hablante"] != t["hablante"] and len(t["texto"]) - pos <= 150
                    and siguiente["inicio"] - t["fin"] <= 3):
                pista += f"; justo después habla {siguiente['hablante']}"
            pistas.append(pista)
    return pistas[:30]


def herramienta_nombres(etiquetas: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": "asignar_nombres",
            "description": "Asigna un nombre a cada etiqueta de hablante del episodio.",
            "parameters": {
                "type": "object",
                "properties": {
                    "asignaciones": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "hablante": {"type": "string", "enum": etiquetas},
                                "nombre": {"type": ["string", "null"]},
                                "confianza": {"type": "number", "description": "de 0 a 1"},
                                "motivo": {"type": "string", "description": "pista en la que te basas"},
                            },
                            "required": ["hablante", "nombre", "confianza", "motivo"],
                        },
                    }
                },
                "required": ["asignaciones"],
            },
        },
    }


def validar_nombres(argumentos: dict, etiquetas: list[str]) -> tuple[dict, list[str]]:
    errores = []
    asignaciones = argumentos.get("asignaciones")
    if isinstance(asignaciones, str):  # algunos modelos devuelven el array como texto
        try:
            asignaciones = json.loads(asignaciones)
        except json.JSONDecodeError:
            asignaciones = None
    if not isinstance(asignaciones, list):
        return {}, ["'asignaciones' tiene que ser una lista"]
    resultado = {}
    for a in asignaciones:
        h = a.get("hablante") if isinstance(a, dict) else None
        if h not in etiquetas:
            errores.append(f"etiqueta desconocida: {h!r}")
            continue
        if h in resultado:
            errores.append(f"{h} aparece dos veces")
            continue
        nombre = a.get("nombre")
        if isinstance(nombre, str):
            nombre = nombre.strip() or None
            if nombre and (nombre.upper().startswith("SPEAKER") or nombre.lower() in {"null", "desconocido"}):
                nombre = None
        confianza = confianza_01(a.get("confianza", 0.5))
        resultado[h] = {"nombre": nombre, "confianza": confianza, "motivo": str(a.get("motivo", ""))[:300]}
    faltan = [h for h in etiquetas if h not in resultado]
    if faltan:
        errores.append(f"faltan etiquetas: {', '.join(faltan)}")
    return resultado, errores


def mezclado(hablante: dict) -> bool:
    """Sus clips suenan a voces distintas: pyannote juntó a dos personas."""
    return hablante.get("coherencia") is not None and hablante["coherencia"] < COHERENCIA_MIN


def mismo_nombre(a: str, b: str) -> bool:
    """«Lola» y «Lola Ilina» son la misma persona: un nombre contiene al otro."""
    x, y = set(normalizar(a).split()), set(normalizar(b).split())
    return bool(x and y) and (x <= y or y <= x)


def nombrar(llm: Ollama, ep: dict, trans: dict, personas: list[dict]) -> dict:
    hablantes = trans["hablantes"]
    etiquetas = sorted(hablantes)
    voz = proponer_por_voz(hablantes, personas, UMBRAL_VOZ)

    limite = MINUTOS_PRESENTACION * 60
    inicio = [t for t in trans["turnos"] if t["inicio"] < limite]
    presentes = {t["hablante"] for t in inicio}
    partes = [contexto_episodio(ep)]
    if personas:
        partes.append("Personas identificadas en otros episodios: " + ", ".join(p["nombre"] for p in personas))
    partes.append(
        "Etiquetas y cuánto habla cada una:\n"
        + "\n".join(
            f"- {h}: {hablantes[h]['segundos'] / 60:.1f} min"
            + (f"; por la voz parece {voz[h]['nombre']} (similitud {voz[h]['similitud']})" if h in voz else "")
            + ("; su voz no es uniforme: puede que mezcle a dos personas" if mezclado(hablantes[h]) else "")
            for h in etiquetas
        )
    )
    partes.append(
        f"Primeros {MINUTOS_PRESENTACION} minutos:\n"
        + "\n".join(f"[{mmss(t['inicio'])}] {t['hablante']}: {t['texto']}" for t in inicio)
    )
    pistas = pistas_nombres(trans)
    if pistas:
        partes.append("Pistas automáticas (presentación y despedida):\n" + "\n".join(pistas))
    # Quien no habla al principio ni tiene huella: unas frases suyas de cualquier parte.
    for h in etiquetas:
        if h in voz or (h in presentes and hablantes[h]["segundos"] > 30):
            continue
        suyos = sorted((t for t in trans["turnos"] if t["hablante"] == h), key=lambda t: -len(t["texto"]))[:3]
        if suyos:
            partes.append(
                f"Algunas frases de {h}:\n"
                + "\n".join(f"[{mmss(t['inicio'])}] {h}: {t['texto'][:400]}" for t in sorted(suyos, key=lambda t: t["inicio"]))
            )

    mensajes = [{"role": "system", "content": SISTEMA_NOMBRES}, {"role": "user", "content": "\n\n".join(partes)}]
    contexto, errores = {}, ["no se llamó a la función"]
    for _ in range(3):
        resp = llm.chat(mensajes, herramientas=[herramienta_nombres(etiquetas)])
        llamadas = [c for c in resp.get("tool_calls") or [] if c["function"]["name"] == "asignar_nombres"]
        if llamadas:
            contexto, errores = validar_nombres(llamadas[0]["function"]["arguments"], etiquetas)
            if not errores:
                break
        mensajes.append({"role": "assistant", "content": resp.get("content", ""), "tool_calls": resp.get("tool_calls") or []})
        mensajes.append({
            "role": "user",
            "content": "La respuesta no es válida: " + "; ".join(errores)
            + ". Llama otra vez a asignar_nombres con todas las etiquetas.",
        })

    resultado = {}
    for h in etiquetas:
        v, c = voz.get(h), contexto.get(h)
        if v and c and c["nombre"] and mismo_nombre(c["nombre"], v["nombre"]):
            nombre, origen, confianza, acuerdo = v["nombre"], "voz", max(v["similitud"], c["confianza"]), True
        elif c and c["nombre"]:
            nombre, origen, confianza, acuerdo = c["nombre"], "contexto", c["confianza"], v is None
        elif v:
            nombre, origen, confianza, acuerdo = v["nombre"], "voz", v["similitud"], False
        else:
            nombre, origen, confianza, acuerdo = None, None, 0.0, True
        resultado[h] = {
            "nombre": nombre,
            "origen": origen,
            "confianza": round(confianza, 3),
            "acuerdo": acuerdo,
            "voz": v,
            "contexto": c,
            "segundos": hablantes[h]["segundos"],
        }
    return {"hablantes": resultado, "errores_validacion": errores}


# ------------------------------------------------------------------ 2. referencias

SISTEMA_REFERENCIAS = """Lees un fragmento de la transcripción automática de un episodio del podcast «No es el fin del mundo», de El Orden Mundial, y anotas las referencias a otros contenidos. Hay tres tipos:

En este podcast «capítulo» y «programa» también significan episodio.

1. episodio: mencionan un episodio ANTERIOR de este mismo podcast. Por ejemplo: "como contamos en el episodio sobre Groenlandia", "esto ya lo hablamos con Jorge Tamames", "si no lo habéis escuchado, tenemos un episodio sobre...", "hicimos uno de la Iglesia católica".
2. promesa: anuncian o prometen un episodio FUTURO de este podcast. Por ejemplo: "haremos un episodio sobre esto", "lo dejamos para otro programa", "la semana que viene venimos con el repaso del año". Decir que un tema daría para un episodio, sin anunciarlo, no es una promesa.
3. obra: citan un contenido externo concreto: un libro, un artículo, un informe o estudio, otro podcast o programa (también los demás de El Orden Mundial, como «Cañones o mantequilla»), un vídeo, un documental, una película o una serie.

Si mencionan un episodio de OTRO podcast (por ejemplo "lo comentamos en el episodio de Cañones"), es tipo obra con obra_tipo podcast y el nombre del podcast como título.

No son referencias:
- Medios o instituciones nombrados de pasada, sin una pieza concreta ("lo dice la ONU"). Una pieza concreta sí lo es ("el New York Times publicó ayer un análisis sobre...").
- La publicidad y los patrocinadores. La descripción del episodio dice qué menciones son publicitarias: lo que se anuncia en ellas no es una referencia, aunque sea un podcast o un libro.
- Personas, cargos, elecciones, leyes, guerras, discursos o declaraciones: no son obras.
- Bromas e hipótesis ("primero leeremos El capital").
- Este mismo episodio ("hoy hablamos de...", "como veremos más adelante").

Para cada referencia:
- minuto: la marca [mm:ss] de la línea donde aparece, copiada tal cual, sin corchetes.
- cita: las palabras exactas de la transcripción donde aparece, copiadas literalmente, como mucho 25 palabras.
- descripcion: de qué trata lo citado, en una frase, con las palabras clave del tema.
- obra_tipo, titulo, autor: solo para obras; si no se dicen, cadena vacía. En episodios y promesas, obra_tipo "ninguno".
- confianza: de 0 a 1, cuánto seguro estás de que es una referencia de ese tipo.

Si no hay ninguna, devuelve la lista vacía. Es mejor no anotar nada que inventar."""

ESQUEMA_REFERENCIAS = {
    "type": "object",
    "properties": {
        "referencias": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "minuto": {"type": "string"},
                    "tipo": {"type": "string", "enum": ["episodio", "promesa", "obra"]},
                    "cita": {"type": "string"},
                    "descripcion": {"type": "string"},
                    "obra_tipo": {"type": "string", "enum": TIPOS_OBRA},
                    "titulo": {"type": "string"},
                    "autor": {"type": "string"},
                    "confianza": {"type": "number"},
                },
                "required": ["minuto", "tipo", "cita", "descripcion", "obra_tipo", "titulo", "autor", "confianza"],
            },
        }
    },
    "required": ["referencias"],
}


def a_segundos(marca: str) -> float | None:
    partes = re.findall(r"\d+", marca or "")
    if not 2 <= len(partes) <= 3:
        return None
    s = 0
    for p in partes:
        s = s * 60 + int(p)
    return float(s)


def extraer(llm: Ollama, ep: dict, trans: dict, nombres: dict[str, str | None]) -> tuple[list[dict], list[dict]]:
    lineas = lineas_de(trans, nombres)
    turnos = trans["turnos"]
    aceptadas, descartadas = [], []
    participantes = ", ".join(sorted({n for n in nombres.values() if n})) or "desconocidos"
    for n, ventana in enumerate(ventanas_de(lineas), 1):
        usuario = (
            f"{contexto_episodio(ep)}\nParticipantes: {participantes}\n\n"
            f"Fragmento {n} ({mmss(ventana[0]['inicio'])} a {mmss(ventana[-1]['inicio'])}):\n"
            + "\n".join(ln["texto"] for ln in ventana)
        )
        resp = llm.chat(
            [{"role": "system", "content": SISTEMA_REFERENCIAS}, {"role": "user", "content": usuario}],
            formato=ESQUEMA_REFERENCIAS,
        )
        try:
            refs = json.loads(resp["content"]).get("referencias", [])
        except json.JSONDecodeError:
            descartadas.append({"motivo": "JSON inválido", "ventana": n, "respuesta": resp["content"][:2000]})
            continue
        palabras = [w for ln in ventana for w in turnos[ln["turno"]]["palabras"]]
        for r in refs:
            r["ventana"] = n
            coincidencia, segundo = localizar_cita(r.get("cita", ""), palabras)
            r["coincidencia_cita"] = round(coincidencia, 2)
            if coincidencia < MIN_COINCIDENCIA_CITA:
                r["motivo_descarte"] = "la cita no aparece en la transcripción"
                descartadas.append(r)
                continue
            r["confianza"] = confianza_01(r.get("confianza"))
            if r.get("tipo") == "obra" and r.get("obra_tipo") in (None, "", "ninguno") \
                    and normalizar(r.get("titulo") or "") in TITULOS_VACIOS:
                r["motivo_descarte"] = "obra sin tipo ni título"
                descartadas.append(r)
                continue
            marca = a_segundos(r.get("minuto", ""))
            r["segundo"] = int(segundo if coincidencia >= 0.8 or marca is None else marca)
            aceptadas.append(r)
    return deduplicar(aceptadas), descartadas


SISTEMA_VERIFICAR = """Revisas una referencia que otro paso ha detectado automáticamente en la transcripción de un episodio de «No es el fin del mundo», el podcast de El Orden Mundial. No te fíes de esa detección: compruébala con el contexto.

En este podcast «capítulo» y «programa» significan episodio: "ese capítulo del Imperio Otomano", "el capítulo de Rusia que hicimos" o "como contamos en el episodio de..." son episodios ANTERIORES, no este. Solo se refieren a este mismo episodio si dicen "este capítulo", "hoy", "más adelante" o hablan de lo dicho antes en la conversación.

Es válida si:
- episodio: hablan de un episodio ANTERIOR de este mismo podcast. Si es de «No es el fin del mundo», el tipo es episodio aunque el detector dijera obra. Si es de otro podcast (como «Cañones o mantequilla»), corrígela a obra con obra_tipo podcast.
- promesa: anuncian que van a hacer o publicar un episodio FUTURO de este podcast. Decir que un tema daría para un episodio no es una promesa.
- obra: citan una obra concreta e identificable: un libro, una pieza periodística concreta, un informe o estudio, otro podcast o programa, un vídeo concreto, un documental, una película o una serie.

No es válida si:
- Es publicidad o patrocinio. La descripción del episodio dice qué menciones son publicitarias.
- Es una persona, un cargo, unas elecciones, una ley, una guerra, un discurso o una declaración.
- Es una broma o una hipótesis.
- Se refiere a este mismo episodio o a algo que se dirá más adelante en él.

Si la descripción del episodio cita la obra, usa el título y el autor tal como aparecen allí (la transcripción escribe mal los nombres).

Explica primero tu razonamiento en "motivo", en dos o tres frases, y después decide."""

ESQUEMA_VERIFICAR = {
    "type": "object",
    "properties": {
        "motivo": {"type": "string"},
        "valida": {"type": "boolean"},
        "tipo": {"type": "string", "enum": ["episodio", "promesa", "obra"]},
        "obra_tipo": {"type": "string", "enum": TIPOS_OBRA},
        "titulo": {"type": "string"},
        "autor": {"type": "string"},
    },
    "required": ["motivo", "valida", "tipo", "obra_tipo", "titulo", "autor"],
}


# ------------------------------------------------------------------ 2b. frases candidatas
# El modelo se salta menciones a episodios propios que hacen de pasada ("hicimos uno
# de la Iglesia católica", "el capítulo mítico de Rusia"). Una búsqueda por patrones
# no se las salta; el modelo solo tiene que clasificar cada frase, que es más fácil.

AUTORREFERENCIA = re.compile(r"\b(episodios?|cap[ií]tulos?|programas?)\b", re.I)
ACTUAL = re.compile(r"\b(este|esta|estos)\s+(episodio|cap[ií]tulo|programa)\b"
                    r"|\b(episodio|cap[ií]tulo|programa)\s+de\s+hoy\b", re.I)
VERBO_REFERENCIA = re.compile(
    r"\b(hicimos|hemos hecho|grabamos|hemos grabado|dedicamos|hemos dedicado|contamos|contábamos|"
    r"hablamos|hablábamos|hemos hablado|explicamos|vimos|tenemos|tuvimos|comentamos|esbozado|tocado|"
    r"recomendamos|escuchad|escuchar|haremos|vamos a hacer|próxim[oa]s?|venimos|traeremos|dedicaremos|"
    r"tendremos|prometimos|se vienen?|que viene)\b", re.I)
OTRAS_PISTAS = re.compile(r"\b(hicimos|hemos hecho|grabamos|tenemos)\s+uno\b"
                          r"|\blo hemos (hablado|tocado|contado|esbozado)\b", re.I)


def frases_candidatas(trans: dict) -> list[dict]:
    candidatas = []
    for i, t in enumerate(trans["turnos"]):
        frases = re.split(r"(?<=[.?!])\s+", t["texto"])
        for k, frase in enumerate(frases):
            sin_actual = ACTUAL.sub(" ", frase)
            if not ((AUTORREFERENCIA.search(sin_actual) and VERBO_REFERENCIA.search(sin_actual))
                    or OTRAS_PISTAS.search(frase)):
                continue
            contexto = " ".join(frases[max(0, k - 1): k + 2])
            candidatas.append({"turno": i, "hablante": t["hablante"], "inicio": t["inicio"],
                               "frase": frase, "contexto": contexto[-700:]})
    return candidatas


SISTEMA_FRASES = """Clasificas frases de la transcripción automática de un episodio de «No es el fin del mundo», el podcast de El Orden Mundial. En este podcast «capítulo» y «programa» significan episodio.

Para cada frase, di si es:
- episodio: mencionan un episodio ANTERIOR concreto de este podcast ("cuando hicimos el episodio de Siria", "como contamos en ese capítulo del Imperio Otomano", "hicimos uno de la Iglesia católica", "en el capítulo de Serbia con Marc Casals").
- promesa: anuncian un episodio FUTURO de este podcast que van a hacer o publicar ("la semana que viene hablaremos de...", "las próximas semanas venimos con el repaso del año", "lo dejaremos para otro episodio").
- ninguna: todo lo demás. Por ejemplo, hablar de este mismo episodio ("en este capítulo veremos..."), decir que un tema daría para un episodio sin anunciarlo, negarlo ("no vamos a hacer un capítulo de eso"), deseos de oyentes, o la sintonía del programa.

En "tema" escribe de qué trata el episodio mencionado, con las palabras clave (por ejemplo "Siria, caída de Asad"). Si es ninguna, cadena vacía."""


def cita_centrada(frase: str, antes: int = 8, total: int = 30) -> str:
    """Hasta `total` palabras de la frase alrededor de la mención al episodio."""
    palabras = frase.split()
    if len(palabras) <= total:
        return frase
    sin_actual = ACTUAL.sub(lambda m: "x" * len(m.group(0)), frase)
    verbos = [v.start() for v in VERBO_REFERENCIA.finditer(sin_actual)]
    menciones = [m.start() for m in AUTORREFERENCIA.finditer(sin_actual)] or \
                [m.start() for m in OTRAS_PISTAS.finditer(frase)]
    # La mención que va con un verbo ("el episodio que hicimos"), no un "algún episodio" suelto.
    pos = min(menciones, key=lambda x: min((abs(x - v) for v in verbos), default=0)) if menciones else 0
    k = len(frase[:pos].split())
    desde = max(0, min(k - antes, len(palabras) - total))
    return " ".join(palabras[desde: desde + total])


def clasificar_frases(llm: Ollama, ep: dict, trans: dict, nombres: dict[str, str | None]) -> list[dict]:
    candidatas = frases_candidatas(trans)
    refs = []
    for inicio in range(0, len(candidatas), 12):
        grupo = candidatas[inicio: inicio + 12]
        lista = "\n".join(
            f"{n}. [{mmss(c['inicio'])}] {nombres.get(c['hablante']) or c['hablante']}: «{c['frase']}» "
            f"(contexto: {c['contexto']})" for n, c in enumerate(grupo, 1))
        esquema = {
            "type": "object",
            "properties": {"frases": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer", "enum": list(range(1, len(grupo) + 1))},
                    "tipo": {"type": "string", "enum": ["episodio", "promesa", "ninguna"]},
                    "tema": {"type": "string"},
                    "confianza": {"type": "number"},
                },
                "required": ["n", "tipo", "tema", "confianza"],
            }}},
            "required": ["frases"],
        }
        resp = llm.chat([{"role": "system", "content": SISTEMA_FRASES},
                         {"role": "user", "content": f"{contexto_episodio(ep)}\n\nFrases:\n{lista}"}],
                        formato=esquema, max_tokens=2000)
        try:
            clasificadas = json.loads(resp["content"]).get("frases", [])
        except json.JSONDecodeError:
            continue
        for f in clasificadas:
            if not isinstance(f, dict) or f.get("tipo") not in ("episodio", "promesa"):
                continue
            n = f.get("n")
            if not isinstance(n, int) or not 1 <= n <= len(grupo):
                continue
            c = grupo[n - 1]
            palabras = trans["turnos"][c["turno"]]["palabras"]
            cita = cita_centrada(c["frase"])
            coincidencia, segundo = localizar_cita(cita, palabras)
            refs.append({
                "minuto": mmss(c["inicio"]), "tipo": f["tipo"], "cita": cita,
                "descripcion": f.get("tema") or c["frase"], "obra_tipo": "ninguno", "titulo": "", "autor": "",
                "confianza": confianza_01(f.get("confianza") or 0.7), "origen": "frases",
                "coincidencia_cita": round(coincidencia, 2),
                "segundo": int(segundo if coincidencia >= 0.8 else c["inicio"]),
            })
    return refs


def verificar(llm: Ollama, ep: dict, trans: dict, refs: list[dict],
              nombres: dict[str, str | None]) -> tuple[list[dict], list[dict]]:
    """Segunda pasada: cada referencia se revisa sola, con su contexto alrededor."""
    turnos = trans["turnos"]
    inicios = [t["inicio"] for t in turnos]
    validas, rechazadas = [], []
    for r in refs:
        i = max(0, next((k for k, s in enumerate(inicios) if s > r["segundo"]), len(turnos)) - 1)
        contexto = "\n".join(f"[{mmss(t['inicio'])}] {nombres.get(t['hablante']) or t['hablante']}: {t['texto']}"
                             for t in turnos[max(0, i - 2): i + 3])[-3500:]
        usuario = (
            f"{contexto_episodio(ep)}\n\nContexto de la transcripción:\n{contexto}\n\n"
            f"Referencia detectada:\n- tipo: {r['tipo']}\n- cita: \"{r['cita']}\"\n- descripción: {r['descripcion']}\n"
            f"- obra_tipo: {r.get('obra_tipo')}; título: {r.get('titulo') or '?'}; autor: {r.get('autor') or '?'}"
        )
        resp = llm.chat(
            [{"role": "system", "content": SISTEMA_VERIFICAR}, {"role": "user", "content": usuario}],
            formato=ESQUEMA_VERIFICAR, max_tokens=1000,
        )
        try:
            v = json.loads(resp["content"])
        except json.JSONDecodeError:
            v = {"valida": True, "motivo": "verificación ilegible: se conserva"}
        r["verificacion"] = v.get("motivo", "")[:400]
        if not v.get("valida"):
            r["motivo_descarte"] = "no pasa la verificación"
            rechazadas.append(r)
            continue
        for campo in ("tipo", "obra_tipo", "titulo", "autor"):
            if v.get(campo) not in (None, ""):
                r[campo] = v[campo]
        for campo in ("titulo", "autor"):  # "ninguno", "?"... son relleno, no datos
            if normalizar(r.get(campo) or "") in TITULOS_VACIOS:
                r[campo] = ""
        if r["tipo"] != "obra":
            r["obra_tipo"] = "ninguno"
        validas.append(r)
    return validas, rechazadas


def deduplicar(refs: list[dict]) -> list[dict]:
    """Las ventanas se solapan: la misma cita puede salir dos veces."""
    refs = sorted(refs, key=lambda r: r["segundo"])
    unicas: list[dict] = []
    for r in refs:
        c = set(normalizar(r["cita"]).split())
        repetida = False
        for u in unicas[-5:]:
            cu = set(normalizar(u["cita"]).split())
            cerca = abs(u["segundo"] - r["segundo"])
            parecida = len(c & cu) / max(len(c | cu), 1) >= 0.5
            mismo_episodio = r["tipo"] == u["tipo"] != "obra" and cerca <= 45
            if cerca <= 90 and (parecida or mismo_episodio):
                repetida = True
                if r.get("confianza", 0) > u.get("confianza", 0):
                    unicas[unicas.index(u)] = r
                break
        if not repetida:
            unicas.append(r)
    return unicas


def corregir_con_descripcion(refs: list[dict], descripcion: str) -> None:
    """Si la descripción lista la obra ("La Iglesia ortodoxa - Kallistos Ware"), usa su
    título y autor: la transcripción escribe mal los nombres propios."""
    fichas = []
    for linea in (descripcion or "").splitlines():
        partes = re.split(r"\s+[-–—]\s+", linea.strip(), maxsplit=1)
        if len(partes) == 2 and 2 <= len(partes[0]) <= 150 and len(partes[1]) <= 100 and "http" not in linea:
            fichas.append((partes[0].strip(), partes[1].strip()))
    for r in refs:
        if r["tipo"] != "obra" or not r.get("titulo"):
            continue
        t = set(normalizar(r["titulo"]).split()) - {"la", "el", "los", "las", "de", "del", "y"}
        for titulo, autor in fichas:
            f = set(normalizar(titulo).split()) - {"la", "el", "los", "las", "de", "del", "y"}
            if t and f and len(t & f) / len(t | f) >= 0.6:
                r["titulo_transcripcion"], r["autor_transcripcion"] = r.get("titulo"), r.get("autor")
                r["titulo"], r["autor"] = titulo, autor
                break


def quitar_repetidas(refs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Tras verificar (que puede cambiar el tipo): repetidas, y «obras podcast» que en
    realidad son la misma mención que un episodio propio a menos de un minuto."""
    unicas = deduplicar(refs)
    quitadas = [r for r in refs if not any(r is u for u in unicas)]
    episodios = [r["segundo"] for r in unicas if r["tipo"] in ("episodio", "promesa")]
    finales = []
    for r in unicas:
        if r["tipo"] == "obra" and r.get("obra_tipo") == "podcast" and any(abs(r["segundo"] - s) <= 60 for s in episodios):
            quitadas.append(r)
        else:
            finales.append(r)
    for r in quitadas:
        r.setdefault("motivo_descarte", "repetida")
    return finales, quitadas


# ------------------------------------------------------------------ 3. emparejado

def consulta_de(ref: dict) -> str:
    return f"{ref['descripcion']} {ref.get('titulo', '')} {ref['cita']}"


INSTRUCCION_CONSULTA = ("Instruct: Dada la mención de un episodio de un podcast de actualidad internacional, "
                        "encuentra la ficha de ese episodio\nQuery: ")


def elegir_episodio(llm: Ollama, ep: dict, ref: dict, buscador: Buscador, vector: list[float] | None) -> dict:
    propio = ep["youtube_id"]
    fecha = ep.get("publicado_en") or "9999-12-31"
    anterior = ref["tipo"] == "episodio"  # una referencia apunta atrás; una promesa, adelante

    def filtro(e: dict) -> bool:
        f = e.get("publicado_en") or ""
        return e["youtube_id"] != propio and (f < fecha if anterior else f > fecha)
    candidatos = buscador.buscar(consulta_de(ref), filtro, vector=vector)
    if not candidatos:
        return {"youtube_id": None, "confianza": 0.0, "motivo": "sin candidatos", "candidatos": []}
    ids = [c["youtube_id"] for c in candidatos]
    lista = "\n".join(
        f"- {c['youtube_id']} ({c.get('publicado_en') or 'antiguo, sin fecha'}): «{c['titulo']}». {c.get('resumen', '')[:300]}" for c in candidatos
    )
    cuando = "anterior" if ref["tipo"] == "episodio" else "futuro, que se anuncia"
    usuario = (
        f"En el episodio «{ep['titulo']}» ({ep.get('publicado_en')}) se menciona un episodio {cuando} del mismo podcast.\n"
        f"Lo que dicen: \"{ref['cita']}\"\nDe qué trata: {ref['descripcion']}\n\n"
        f"Candidatos:\n{lista}\n\nExplica primero en \"motivo\", en dos o tres frases, qué candidato encaja y por qué. "
        "Elige un candidato solo si su tema coincide claramente con lo que dicen; si ninguno coincide, o dudas, "
        "responde \"ninguno\". Es mejor no emparejar que emparejar mal."
    )
    esquema = {
        "type": "object",
        "properties": {
            "motivo": {"type": "string"},
            "youtube_id": {"type": "string", "enum": [*ids, "ninguno"]},
            "confianza": {"type": "number"},
        },
        "required": ["motivo", "youtube_id", "confianza"],
    }
    d = {"youtube_id": "ninguno", "confianza": 0.0, "motivo": "JSON inválido"}
    mensajes = [{"role": "user", "content": usuario}]
    for _ in range(2):  # si se corta por largo, otra vez pidiendo brevedad
        resp = llm.chat(mensajes, formato=esquema, max_tokens=1500)
        try:
            d = json.loads(resp["content"])
            break
        except json.JSONDecodeError:
            mensajes = [{"role": "user", "content": usuario + "\n\nSé muy breve en \"motivo\": una frase."}]
    elegido = d.get("youtube_id") if d.get("youtube_id") in ids else None
    return {
        "youtube_id": elegido,
        "confianza": confianza_01(d.get("confianza") or 0.0) if elegido else 0.0,
        "motivo": str(d.get("motivo", ""))[:600],
        "candidatos": [{k: c.get(k) for k in ("youtube_id", "titulo", "puntuacion", "bm25", "semantica")} for c in candidatos],
    }


def elegir_enlace(llm: Ollama, ref: dict, enlaces: list[dict]) -> str | None:
    if not enlaces:
        return None
    urls = [e["url"] for e in enlaces]
    lista = "\n".join(f"- {e['url']} — {e.get('titulo') or 'sin título'}" for e in enlaces)
    usuario = (
        f"En un episodio citan esta obra:\nLo que dicen: \"{ref['cita']}\"\nTipo: {ref.get('obra_tipo')}; "
        f"título: {ref.get('titulo') or '?'}; autor: {ref.get('autor') or '?'}; de qué trata: {ref['descripcion']}\n\n"
        f"Enlaces de la descripción del episodio:\n{lista}\n\n"
        "¿Cuál de los enlaces es esa obra? Responde \"ninguno\" si no está."
    )
    esquema = {
        "type": "object",
        "properties": {"url": {"type": "string", "enum": [*urls, "ninguno"]}},
        "required": ["url"],
    }
    resp = llm.chat([{"role": "user", "content": usuario}], formato=esquema, max_tokens=200)
    try:
        url = json.loads(resp["content"]).get("url")
    except json.JSONDecodeError:
        return None
    return url if url in urls else None


# ------------------------------------------------------------------ episodio y lote

def analizar_episodio(llm: Ollama, ep: dict, trans: dict, personas: list[dict], buscador: Buscador,
                      modelo_embeddings: str | None) -> dict:
    reloj = Reloj()
    tokens0 = dict(llm.tokens)
    with reloj.medir("nombres"):
        n = nombrar(llm, ep, trans, personas)
    nombres = {h: d["nombre"] for h, d in n["hablantes"].items()}
    log(f"  nombres: {nombres}")
    with reloj.medir("referencias"):
        refs, descartadas = extraer(llm, ep, trans, nombres)
        de_frases = clasificar_frases(llm, ep, trans, nombres)
        refs = deduplicar(refs + de_frases)
    log(f"  {len(refs)} referencias por verificar ({len(de_frases)} de frases candidatas)")
    with reloj.medir("verificacion"):
        refs, rechazadas = verificar(llm, ep, trans, refs, nombres)
        descartadas += rechazadas
        refs, repetidas = quitar_repetidas(refs)
        descartadas += repetidas
        corregir_con_descripcion(refs, ep.get("descripcion") or "")
    log(f"  {len(refs)} referencias tras verificar")
    with reloj.medir("emparejado"):
        de_episodio = [r for r in refs if r["tipo"] in ("episodio", "promesa")]
        vectores = (llm.embeber([INSTRUCCION_CONSULTA + consulta_de(r) for r in de_episodio], modelo_embeddings)
                    if modelo_embeddings and de_episodio else [None] * len(de_episodio))
        for r, v in zip(de_episodio, vectores):
            r["episodio"] = elegir_episodio(llm, ep, r, buscador, v)
        for r in refs:
            if r["tipo"] == "obra":
                r["enlace"] = elegir_enlace(llm, r, ep.get("enlaces") or [])
    return {
        "tokens": {k: llm.tokens[k] - tokens0[k] for k in tokens0},
        "modelo_embeddings": modelo_embeddings,
        "youtube_id": ep["youtube_id"],
        "modelo": llm.modelo,
        "version_prompt": VERSION_PROMPT,
        "tiempos": reloj.tiempos,
        "hablantes": n["hablantes"],
        "errores_validacion_nombres": n["errores_validacion"],
        "referencias": refs,
        "descartadas": descartadas,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("lote", type=Path)
    ap.add_argument("--modelo", default=os.environ.get("NFM_LLM", "qwen3:14b"))
    ap.add_argument("--contexto", type=int, default=int(os.environ.get("NFM_LLM_CONTEXTO", "16384")))
    ap.add_argument("--embeddings", default=os.environ.get("NFM_EMBEDDINGS", "qwen3-embedding:0.6b"),
                    help="modelo de embeddings de ollama; vacío para buscar solo por palabras")
    ap.add_argument("--salida", default="analisis", help="subcarpeta de salida (para comparar modelos)")
    ap.add_argument("--hasta", type=float, default=None)
    args = ap.parse_args()

    lote = leer_json(args.lote / "lote.json")
    catalogo = leer_json(args.lote / "catalogo.json")
    voces = leer_json(args.lote / "voces.json") if (args.lote / "voces.json").exists() else {"personas": []}
    entrada = args.lote / "salida" / "transcripciones"
    salida = args.lote / "salida" / args.salida
    errores = args.lote / "salida" / "errores"
    pendientes = [
        e for e in lote["episodios"]
        if (entrada / f"{e['youtube_id']}.json").exists() and not (salida / f"{e['youtube_id']}.json").exists()
    ]
    log(f"Lote {lote['nombre']}: {len(pendientes)} episodios por analizar con {args.modelo}")
    if not pendientes:
        return

    llm = Ollama(args.modelo, args.contexto)
    vectores = None
    if args.embeddings:
        log(f"Embeddings del catálogo ({len(catalogo)} episodios) con {args.embeddings}")
        vectores = llm.embeber([Buscador.texto_documento(e) for e in catalogo], args.embeddings)
    buscador = Buscador(catalogo, vectores)
    try:
        for ep in pendientes:
            yid = ep["youtube_id"]
            if args.hasta and time.time() + 900 > args.hasta:
                log("Sin tiempo para más episodios")
                break
            log(f"Analizando {yid}: {ep['titulo']}")
            t0 = time.time()
            try:
                datos = analizar_episodio(llm, ep, leer_json(entrada / f"{yid}.json"), voces["personas"], buscador,
                                          args.embeddings or None)
            except Exception:
                errores.mkdir(parents=True, exist_ok=True)
                (errores / f"{yid}-analisis.txt").write_text(traceback.format_exc(), encoding="utf-8")
                log(f"Error en {yid}; sigo con el siguiente")
                continue
            escribir_json(salida / f"{yid}.json", datos)
            log(f"Hecho {yid} en {time.time() - t0:.0f} s: {len(datos['referencias'])} referencias, "
                f"{len(datos['descartadas'])} descartadas, tiempos {datos['tiempos']}")
    finally:
        llm.cerrar()


if __name__ == "__main__":
    main()
