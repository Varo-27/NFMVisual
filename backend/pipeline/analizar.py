"""Job 2: pone nombre a los hablantes y extrae las referencias con un LLM local.

    python -m backend.pipeline.analizar LOTE [--modelo qwen3:14b]

Lee LOTE/lote.json, LOTE/catalogo.json, LOTE/voces.json y las transcripciones de
LOTE/salida/transcripciones/, y deja LOTE/salida/analisis/<youtube_id>.json.

1. Nombres: las huellas de voz proponen; Qwen lee la descripción y los primeros
   minutos, confirma o corrige y nombra a los que faltan llamando a la función
   `asignar_nombres`. El script valida la llamada antes de aplicarla.
2. Referencias: Qwen recorre la transcripción por ventanas y devuelve JSON con un
   esquema fijo. Las citas que no aparecen en la transcripción se descartan.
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
from .similitud import Buscador, localizar_cita, proponer_por_voz

VERSION_PROMPT = "2026-12-23.2"
MINUTOS_PRESENTACION = 5
VENTANA_CARACTERES = 14000
SOLAPE_CARACTERES = 1500
MIN_COINCIDENCIA_CITA = 0.6
UMBRAL_VOZ = float(os.environ.get("NFM_UMBRAL_VOZ", "0.6"))
TIPOS_OBRA = ["libro", "articulo", "podcast", "video", "pelicula", "serie", "informe", "otro", "ninguno"]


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
- A quién se dirigen por su nombre justo antes de que hable ("¿Qué tal, David?" suele ir seguido de un turno de David).
- Quién se presenta a sí mismo o es presentado.
- Los participantes que nombra la descripción del episodio.

Las propuestas por huella de voz vienen de personas ya identificadas en otros episodios: confírmalas salvo que el contexto las contradiga claramente.

Usa el nombre completo tal como aparece en la descripción o en la lista de personas conocidas. Si no hay pistas suficientes para una etiqueta, pon nombre null. Una etiqueta que habla muy poco puede ser una sintonía, un corte de audio o un error de separación: ponle null salvo que esté claro quién es.

Responde llamando una sola vez a la función asignar_nombres con todas las etiquetas."""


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
        try:
            confianza = min(max(float(a.get("confianza", 0.5)), 0.0), 1.0)
        except (TypeError, ValueError):
            confianza = 0.5
        resultado[h] = {"nombre": nombre, "confianza": confianza, "motivo": str(a.get("motivo", ""))[:300]}
    faltan = [h for h in etiquetas if h not in resultado]
    if faltan:
        errores.append(f"faltan etiquetas: {', '.join(faltan)}")
    return resultado, errores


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
            for h in etiquetas
        )
    )
    partes.append(
        f"Primeros {MINUTOS_PRESENTACION} minutos:\n"
        + "\n".join(f"[{mmss(t['inicio'])}] {t['hablante']}: {t['texto']}" for t in inicio)
    )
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
        if v and c and c["nombre"] and normalizar(c["nombre"]) == normalizar(v["nombre"]):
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

1. episodio: mencionan un episodio ANTERIOR de este mismo podcast. Por ejemplo: "como contamos en el episodio sobre Groenlandia", "esto ya lo hablamos con Jorge Tamames", "si no lo habéis escuchado, tenemos un episodio sobre...".
2. promesa: anuncian o prometen un episodio FUTURO de este podcast. Por ejemplo: "haremos un episodio sobre esto", "esto da para un episodio entero", "lo dejamos para otro programa".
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
            marca = a_segundos(r.get("minuto", ""))
            r["segundo"] = int(segundo if coincidencia >= 0.8 or marca is None else marca)
            aceptadas.append(r)
    return deduplicar(aceptadas), descartadas


SISTEMA_VERIFICAR = """Revisas una referencia que otro paso ha detectado automáticamente en la transcripción de un episodio de «No es el fin del mundo», el podcast de El Orden Mundial. No te fíes de esa detección: compruébala con el contexto.

Es válida si:
- episodio: hablan de un episodio ANTERIOR de este mismo podcast. Si es de otro podcast (como «Cañones o mantequilla»), corrígela a obra con obra_tipo podcast.
- promesa: anuncian un episodio FUTURO concreto de este podcast.
- obra: citan una obra concreta e identificable: un libro, una pieza periodística concreta, un informe o estudio, otro podcast o programa, un vídeo concreto, un documental, una película o una serie.

No es válida si:
- Es publicidad o patrocinio. La descripción del episodio dice qué menciones son publicitarias.
- Es una persona, un cargo, unas elecciones, una ley, una guerra, un discurso o una declaración.
- Es una broma o una hipótesis.
- Se refiere a este mismo episodio o a algo que se dirá más adelante en él.

Explica primero tu razonamiento en "motivo" y después decide."""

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
            formato=ESQUEMA_VERIFICAR, max_tokens=600,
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
            if abs(u["segundo"] - r["segundo"]) <= 90 and len(c & cu) / max(len(c | cu), 1) >= 0.5:
                repetida = True
                if r.get("confianza", 0) > u.get("confianza", 0):
                    unicas[unicas.index(u)] = r
                break
        if not repetida:
            unicas.append(r)
    return unicas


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
        f"- {c['youtube_id']} ({c.get('publicado_en')}): «{c['titulo']}». {c.get('resumen', '')[:300]}" for c in candidatos
    )
    cuando = "anterior" if ref["tipo"] == "episodio" else "futuro, que se anuncia"
    usuario = (
        f"En el episodio «{ep['titulo']}» ({ep.get('publicado_en')}) se menciona un episodio {cuando} del mismo podcast.\n"
        f"Lo que dicen: \"{ref['cita']}\"\nDe qué trata: {ref['descripcion']}\n\n"
        f"Candidatos:\n{lista}\n\nExplica primero en \"motivo\" de qué trata cada candidato posible y si encaja. "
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
    resp = llm.chat([{"role": "user", "content": usuario}], formato=esquema, max_tokens=800)
    try:
        d = json.loads(resp["content"])
    except json.JSONDecodeError:
        d = {"youtube_id": "ninguno", "confianza": 0.0, "motivo": "JSON inválido"}
    elegido = d.get("youtube_id") if d.get("youtube_id") in ids else None
    return {
        "youtube_id": elegido,
        "confianza": float(d.get("confianza") or 0.0) if elegido else 0.0,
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
    with reloj.medir("referencias"):
        refs, descartadas = extraer(llm, ep, trans, nombres)
    with reloj.medir("verificacion"):
        refs, rechazadas = verificar(llm, ep, trans, refs, nombres)
        descartadas += rechazadas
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
