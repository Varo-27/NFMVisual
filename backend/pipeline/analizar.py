"""Job 2: pone nombre a los hablantes y extrae las referencias con un LLM local.

    python -m backend.pipeline.analizar LOTE [--salida CARPETA] [--hasta EPOCH]

Lee LOTE/lote.json, LOTE/catalogo.json, LOTE/voces.json y las transcripciones de
LOTE/salida/transcripciones/, y deja LOTE/salida/analisis/<youtube_id>.json. Los
modelos se eligen con NFM_LLM y NFM_EMBEDDINGS.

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
import re
import time
from bisect import bisect_right
from pathlib import Path

from .comun import (
    WORK_TYPES,
    StepTimer,
    is_placeholder,
    write_json,
    save_error_trace,
    read_json,
    log,
    format_timestamp,
    normalize_text,
)
from .llm import NUMBER_SCHEMA, STRING_SCHEMA, OllamaClient, array_schema, object_schema, enum_schema
from .similitud import EpisodeSearchIndex, locate_quote, propose_names_by_voice, jaccard_similarity

PROMPT_VERSION = "2026-12-24.1"
INTRO_MINUTES = 5
OUTRO_MINUTES = 4
WINDOW_CHARS = 14000
WINDOW_OVERLAP_CHARS = 1500
MIN_QUOTE_MATCH = 0.6
MIN_SECONDS_PER_EPISODE = 900  # no empezar un episodio si queda menos que esto hasta --hasta
WORK_TYPE_SCHEMA = enum_schema([*WORK_TYPES, "ninguno"])


def normalize_confidence(value) -> float:
    """El modelo a veces da la confianza sobre 10 o sobre 100."""
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.5
    if confidence > 1:
        confidence = confidence / 100 if confidence > 10 else confidence / 10
    return round(min(max(confidence, 0.0), 1.0), 3)


# ------------------------------------------------------------------ texto

def format_turn(turn: dict, speaker_names: dict[str, str | None], max_chars: int | None = None) -> str:
    label = turn["hablante"]
    return f"[{format_timestamp(turn['inicio'])}] {speaker_names.get(label) or label}: {turn['texto'][:max_chars]}"


def split_into_windows(turns: list[dict], speaker_names: dict[str, str | None]) -> list[list[dict]]:
    """Trocea los turnos en ventanas de ~WINDOW_CHARS que se solapan un poco."""
    line_lengths = [len(format_turn(turn, speaker_names)) + 1 for turn in turns]
    windows, start, window_length = [], 0, 0
    for end, line_length in enumerate(line_lengths, 1):
        window_length += line_length
        if window_length < WINDOW_CHARS and end < len(turns):
            continue
        windows.append(turns[start:end])
        previous_start, start, window_length = start, end, 0
        while window_length < WINDOW_OVERLAP_CHARS and start > previous_start:
            start -= 1
            window_length += line_lengths[start]
    return windows


def describe_episode(episode: dict) -> str:
    return (
        f"Episodio: «{episode['titulo']}» (publicado el {episode['publicado_en']})\n"
        f"Descripción:\n{episode['descripcion'].strip()[:1500]}"
    )


# ------------------------------------------------------------------ 1. nombres

SPEAKER_NAMES_PROMPT = """Identificas a los hablantes de un episodio del podcast «No es el fin del mundo», de El Orden Mundial.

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
PROPER_NAME_PATTERN = re.compile(r"[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)?")
NON_NAME_WORDS = {"No", "El", "La", "Los", "Las", "Un", "Una", "Orden", "Mundial", "Fin", "Mundo", "Pero", "Bueno",
                  "Pues", "Sí", "Vale", "Claro", "Hola", "Gracias", "Spotify", "Youtube", "YouTube"}
INTRODUCTION_PATTERN = re.compile(
    r"(acompañan?|con nosotr[oa]s|bienvenid[oa]s?|gracias|saludamos a|presentamos a|tenemos a)$", re.I
)


def find_addressed_names(text: str) -> list[tuple[str, int]]:
    """Nombres propios en posición de vocativo, con su posición en el texto:
    ", Lola," / ", Edu." / "Eduardo Saldaña, ¿qué tal?" / "nos acompaña Ana López" /
    "Lola y Lina, ¿qué tal?". Las enumeraciones de lugares se cuelan a veces."""
    candidates = []
    for match in PROPER_NAME_PATTERN.finditer(text):
        text_before, text_after = text[: match.start()].rstrip(), text[match.end():].lstrip()
        if not text_before or text_before[-1] in ".?!¿¡" or match.group(0).split()[0] in NON_NAME_WORDS:
            continue
        is_between_commas = text_before.endswith(",") and (not text_after or text_after[0] in ",.?!")
        is_asked = text_after.startswith("?") or re.match(r",\s*¿", text_after) is not None
        is_introduced = INTRODUCTION_PATTERN.search(text_before) is not None
        candidates.append((match.group(0), match.start(), is_between_commas or is_asked or is_introduced, text_after))
    addressed_names = []
    for index, (name, position, is_addressed, text_after) in enumerate(candidates):
        # "Lola y Lina, ¿qué tal?": el primero vale si el segundo vale.
        if not is_addressed and index + 1 < len(candidates) and candidates[index + 1][2] \
                and re.match(r"y\s+" + re.escape(candidates[index + 1][0]), text_after):
            is_addressed = True
        if is_addressed:
            addressed_names.append((name, position))
    return addressed_names


def build_name_hints(turns: list[dict]) -> list[str]:
    """Quién se dirige a quién por su nombre, al principio y al final del episodio
    (presentaciones y despedidas), y quién habla justo después."""
    hints = []
    for index, turn in enumerate(turns):
        if INTRO_MINUTES * 60 <= turn["inicio"] < turns[-1]["fin"] - OUTRO_MINUTES * 60:
            continue
        next_turn = turns[index + 1] if index + 1 < len(turns) else None
        first_positions: dict[str, int] = {}
        for name, position in find_addressed_names(turn["texto"]):
            first_positions.setdefault(name, position)
        for name, position in first_positions.items():
            hint = f"- [{format_timestamp(turn['inicio'])}] {turn['hablante']} se dirige a «{name}»"
            # Solo si el nombre va al final del turno y el otro contesta enseguida.
            if (next_turn and next_turn["hablante"] != turn["hablante"] and len(turn["texto"]) - position <= 150
                    and next_turn["inicio"] - turn["fin"] <= 3):
                hint += f"; justo después habla {next_turn['hablante']}"
            hints.append(hint)
    return hints[:30]


def build_assign_names_tool(labels: list[str]) -> dict:
    assignment_schema = object_schema(
        hablante=enum_schema(labels),
        nombre={"type": ["string", "null"]},
        confianza={"type": "number", "description": "de 0 a 1"},
        motivo={"type": "string", "description": "pista en la que te basas"},
    )
    return {
        "type": "function",
        "function": {
            "name": "asignar_nombres",
            "description": "Asigna un nombre a cada etiqueta de hablante del episodio.",
            "parameters": object_schema(asignaciones=array_schema(assignment_schema)),
        },
    }


def validate_name_assignments(arguments: dict, labels: list[str]) -> tuple[dict, list[str]]:
    errors = []
    assignments = arguments.get("asignaciones")
    if isinstance(assignments, str):  # algunos modelos devuelven el array como texto
        try:
            assignments = json.loads(assignments)
        except json.JSONDecodeError:
            assignments = None
    if not isinstance(assignments, list):
        return {}, ["'asignaciones' tiene que ser una lista"]
    valid_assignments = {}
    for assignment in assignments:
        label = assignment.get("hablante") if isinstance(assignment, dict) else None
        if label not in labels:
            errors.append(f"etiqueta desconocida: {label!r}")
            continue
        if label in valid_assignments:
            errors.append(f"{label} aparece dos veces")
            continue
        name = assignment.get("nombre")
        if isinstance(name, str):
            name = name.strip() or None
            if name and (name.upper().startswith("SPEAKER") or name.lower() in {"null", "desconocido"}):
                name = None
        valid_assignments[label] = {"nombre": name, "confianza": normalize_confidence(assignment.get("confianza")),
                                    "motivo": str(assignment.get("motivo", ""))[:300]}
    missing_labels = [label for label in labels if label not in valid_assignments]
    if missing_labels:
        errors.append(f"faltan etiquetas: {', '.join(missing_labels)}")
    return valid_assignments, errors


def is_same_person(first_name: str, second_name: str) -> bool:
    """«Lola» y «Lola Ilina» son la misma persona: un nombre contiene al otro."""
    first_words, second_words = set(normalize_text(first_name).split()), set(normalize_text(second_name).split())
    return bool(first_words and second_words) and (first_words <= second_words or second_words <= first_words)


def identify_speakers(llm: OllamaClient, episode: dict, transcript: dict, people: list[dict]) -> dict:
    speakers = transcript["hablantes"]
    labels = sorted(speakers)
    voice_proposals = propose_names_by_voice(speakers, people)

    intro_turns = [turn for turn in transcript["turnos"] if turn["inicio"] < INTRO_MINUTES * 60]
    intro_speakers = {turn["hablante"] for turn in intro_turns}
    prompt_sections = [describe_episode(episode)]
    if people:
        prompt_sections.append(
            "Personas identificadas en otros episodios: " + ", ".join(person["nombre"] for person in people)
        )
    prompt_sections.append(
        "Etiquetas y cuánto habla cada una:\n"
        + "\n".join(
            f"- {label}: {speakers[label]['segundos'] / 60:.1f} min"
            + (
                f"; por la voz parece {voice_proposals[label]['nombre']} (similitud {voice_proposals[label]['similitud']})"
                if label in voice_proposals
                else ""
            )
            for label in labels
        )
    )
    prompt_sections.append(
        f"Primeros {INTRO_MINUTES} minutos:\n" + "\n".join(format_turn(turn, {}) for turn in intro_turns)
    )
    hints = build_name_hints(transcript["turnos"])
    if hints:
        prompt_sections.append("Pistas automáticas (presentación y despedida):\n" + "\n".join(hints))
    # Quien no habla al principio ni tiene huella: unas frases suyas de cualquier parte.
    for label in labels:
        if label in voice_proposals or (label in intro_speakers and speakers[label]["segundos"] > 30):
            continue
        own_turns = sorted(
            (turn for turn in transcript["turnos"] if turn["hablante"] == label), key=lambda turn: -len(turn["texto"])
        )[:3]
        if own_turns:
            own_turns.sort(key=lambda turn: turn["inicio"])
            prompt_sections.append(
                f"Algunas frases de {label}:\n" + "\n".join(format_turn(turn, {}, 400) for turn in own_turns)
            )

    messages = [
        {"role": "system", "content": SPEAKER_NAMES_PROMPT},
        {"role": "user", "content": "\n\n".join(prompt_sections)},
    ]
    context_proposals, errors = {}, ["no se llamó a la función"]
    for _ in range(3):
        response = llm.chat(messages, tools=[build_assign_names_tool(labels)])
        tool_calls = [
            tool_call
            for tool_call in response.get("tool_calls") or []
            if tool_call["function"]["name"] == "asignar_nombres"
        ]
        if tool_calls:
            context_proposals, errors = validate_name_assignments(tool_calls[0]["function"]["arguments"], labels)
            if not errors:
                break
        messages.append(
            {
                "role": "assistant",
                "content": response.get("content", ""),
                "tool_calls": response.get("tool_calls") or [],
            }
        )
        messages.append({
            "role": "user",
            "content": "La respuesta no es válida: " + "; ".join(errors)
            + ". Llama otra vez a asignar_nombres con todas las etiquetas.",
        })

    identified_speakers = {}
    for label in labels:
        voice_proposal, context_proposal = voice_proposals.get(label), context_proposals.get(label)
        if (
            voice_proposal
            and context_proposal
            and context_proposal["nombre"]
            and is_same_person(context_proposal["nombre"], voice_proposal["nombre"])
        ):
            name, source, confidence, sources_agree = (
                voice_proposal["nombre"],
                "voz",
                max(voice_proposal["similitud"], context_proposal["confianza"]),
                True,
            )
        elif context_proposal and context_proposal["nombre"]:
            name, source, confidence, sources_agree = (
                context_proposal["nombre"],
                "contexto",
                context_proposal["confianza"],
                voice_proposal is None,
            )
        elif voice_proposal:
            name, source, confidence, sources_agree = (
                voice_proposal["nombre"],
                "voz",
                voice_proposal["similitud"],
                False,
            )
        else:
            name, source, confidence, sources_agree = None, None, 0.0, True
        identified_speakers[label] = {
            "nombre": name,
            "origen": source,
            "confianza": round(confidence, 3),
            "acuerdo": sources_agree,
            "voz": voice_proposal,
            "contexto": context_proposal,
            "segundos": speakers[label]["segundos"],
        }
    return {"hablantes": identified_speakers, "errores_validacion": errors}


# ------------------------------------------------------------------ 2. referencias

REFERENCES_PROMPT = """Lees un fragmento de la transcripción automática de un episodio del podcast «No es el fin del mundo», de El Orden Mundial, y anotas las referencias a otros contenidos. Hay tres tipos:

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

REFERENCES_SCHEMA = object_schema(referencias=array_schema(object_schema(
    minuto=STRING_SCHEMA,
    tipo=enum_schema(["episodio", "promesa", "obra"]),
    cita=STRING_SCHEMA,
    descripcion=STRING_SCHEMA,
    obra_tipo=WORK_TYPE_SCHEMA,
    titulo=STRING_SCHEMA,
    autor=STRING_SCHEMA,
    confianza=NUMBER_SCHEMA,
)))


def parse_timestamp(timestamp: str) -> float | None:
    parts = re.findall(r"\d+", timestamp)
    if not 2 <= len(parts) <= 3:
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return float(seconds)


def extract_references(
    llm: OllamaClient, episode: dict, transcript: dict, speaker_names: dict[str, str | None]
) -> tuple[list[dict], list[dict]]:
    accepted, discarded = [], []
    participants = ", ".join(sorted({name for name in speaker_names.values() if name})) or "desconocidos"
    for window_number, window in enumerate(split_into_windows(transcript["turnos"], speaker_names), 1):
        user_prompt = (
            f"{describe_episode(episode)}\nParticipantes: {participants}\n\n"
            f"Fragmento {window_number} ({format_timestamp(window[0]['inicio'])} a {format_timestamp(window[-1]['inicio'])}):\n"
            + "\n".join(format_turn(turn, speaker_names) for turn in window)
        )
        response = llm.chat_json(REFERENCES_PROMPT, user_prompt, REFERENCES_SCHEMA)
        if response is None:
            discarded.append({"motivo_descarte": "JSON inválido", "ventana": window_number})
            continue
        words = [word for turn in window for word in turn["palabras"]]
        for reference in response["referencias"]:
            match_ratio, quote_second = locate_quote(reference["cita"], words)
            reference.update(
                ventana=window_number,
                coincidencia_cita=round(match_ratio, 2),
                confianza=normalize_confidence(reference["confianza"]),
            )
            if match_ratio < MIN_QUOTE_MATCH:
                discarded.append({**reference, "motivo_descarte": "la cita no aparece en la transcripción"})
            elif (
                reference["tipo"] == "obra"
                and reference["obra_tipo"] == "ninguno"
                and is_placeholder(reference["titulo"])
            ):
                discarded.append({**reference, "motivo_descarte": "obra sin tipo ni título"})
            else:
                marked_second = parse_timestamp(reference["minuto"])
                reference["segundo"] = int(
                    quote_second if match_ratio >= 0.8 or marked_second is None else marked_second
                )
                accepted.append(reference)
    return deduplicate_references(accepted), discarded


VERIFICATION_PROMPT = """Revisas una referencia que otro paso ha detectado automáticamente en la transcripción de un episodio de «No es el fin del mundo», el podcast de El Orden Mundial. No te fíes de esa detección: compruébala con el contexto.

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

VERIFICATION_SCHEMA = object_schema(
    motivo=STRING_SCHEMA,
    valida={"type": "boolean"},
    tipo=enum_schema(["episodio", "promesa", "obra"]),
    obra_tipo=WORK_TYPE_SCHEMA,
    titulo=STRING_SCHEMA,
    autor=STRING_SCHEMA,
)


# ------------------------------------------------------------------ 2b. frases candidatas
# El modelo se salta menciones a episodios propios que hacen de pasada ("hicimos uno
# de la Iglesia católica", "el capítulo mítico de Rusia"). Una búsqueda por patrones
# no se las salta; el modelo solo tiene que clasificar cada frase, que es más fácil.

EPISODE_MENTION_PATTERN = re.compile(r"\b(episodios?|cap[ií]tulos?|programas?)\b", re.I)
CURRENT_EPISODE_PATTERN = re.compile(r"\b(este|esta|estos)\s+(episodio|cap[ií]tulo|programa)\b"
                                     r"|\b(episodio|cap[ií]tulo|programa)\s+de\s+hoy\b", re.I)
REFERENCE_VERB_PATTERN = re.compile(
    r"\b(hicimos|hemos hecho|grabamos|hemos grabado|dedicamos|hemos dedicado|contamos|contábamos|"
    r"hablamos|hablábamos|hemos hablado|explicamos|vimos|tenemos|tuvimos|comentamos|esbozado|tocado|"
    r"recomendamos|escuchad|escuchar|haremos|vamos a hacer|próxim[oa]s?|venimos|traeremos|dedicaremos|"
    r"tendremos|prometimos|se vienen?|que viene)\b", re.I)
IMPLICIT_MENTION_PATTERN = re.compile(r"\b(hicimos|hemos hecho|grabamos|tenemos)\s+uno\b"
                                      r"|\blo hemos (hablado|tocado|contado|esbozado)\b", re.I)


def find_candidate_sentences(turns: list[dict]) -> list[dict]:
    candidates = []
    for turn in turns:
        sentences = re.split(r"(?<=[.?!])\s+", turn["texto"])
        for index, sentence in enumerate(sentences):
            sentence_without_current = CURRENT_EPISODE_PATTERN.sub(" ", sentence)
            if (
                EPISODE_MENTION_PATTERN.search(sentence_without_current)
                and REFERENCE_VERB_PATTERN.search(sentence_without_current)
            ) or IMPLICIT_MENTION_PATTERN.search(sentence):
                context = " ".join(sentences[max(0, index - 1): index + 2])
                candidates.append({"turno": turn, "frase": sentence, "contexto": context[-700:]})
    return candidates


SENTENCES_PROMPT = """Clasificas frases de la transcripción automática de un episodio de «No es el fin del mundo», el podcast de El Orden Mundial. En este podcast «capítulo» y «programa» significan episodio.

Para cada frase, di si es:
- episodio: mencionan un episodio ANTERIOR concreto de este podcast ("cuando hicimos el episodio de Siria", "como contamos en ese capítulo del Imperio Otomano", "hicimos uno de la Iglesia católica", "en el capítulo de Serbia con Marc Casals").
- promesa: anuncian un episodio FUTURO de este podcast que van a hacer o publicar ("la semana que viene hablaremos de...", "las próximas semanas venimos con el repaso del año", "lo dejaremos para otro episodio").
- ninguna: todo lo demás. Por ejemplo, hablar de este mismo episodio ("en este capítulo veremos..."), decir que un tema daría para un episodio sin anunciarlo, negarlo ("no vamos a hacer un capítulo de eso"), deseos de oyentes, o la sintonía del programa.

En "tema" escribe de qué trata el episodio mencionado, con las palabras clave (por ejemplo "Siria, caída de Asad"). Si es ninguna, cadena vacía."""


def center_quote_on_mention(sentence: str, words_before: int = 8, max_words: int = 30) -> str:
    """Hasta `max_words` palabras de la frase alrededor de la mención al episodio."""
    words = sentence.split()
    if len(words) <= max_words:
        return sentence
    masked_sentence = CURRENT_EPISODE_PATTERN.sub(lambda match: "x" * len(match.group(0)), sentence)
    verb_positions = [match.start() for match in REFERENCE_VERB_PATTERN.finditer(masked_sentence)]
    mention_positions = [match.start() for match in EPISODE_MENTION_PATTERN.finditer(masked_sentence)] or \
                [match.start() for match in IMPLICIT_MENTION_PATTERN.finditer(sentence)]
    # La mención que va con un verbo ("el episodio que hicimos"), no un "algún episodio" suelto.
    mention_position = (
        min(
            mention_positions,
            key=lambda candidate_position: min(
                (abs(candidate_position - verb_position) for verb_position in verb_positions), default=0
            ),
        )
        if mention_positions
        else 0
    )
    mention_word_index = len(sentence[:mention_position].split())
    first_word_index = max(0, min(mention_word_index - words_before, len(words) - max_words))
    return " ".join(words[first_word_index: first_word_index + max_words])


def classify_candidate_sentences(
    llm: OllamaClient, episode: dict, transcript: dict, speaker_names: dict[str, str | None]
) -> list[dict]:
    candidates = find_candidate_sentences(transcript["turnos"])
    references = []
    for start in range(0, len(candidates), 12):
        chunk = candidates[start: start + 12]
        numbered_sentences = "\n".join(
            f"{number}. {format_turn({**candidate['turno'], 'texto': '«' + candidate['frase'] + '»'}, speaker_names)}"
            f" (contexto: {candidate['contexto']})"
            for number, candidate in enumerate(chunk, 1)
        )
        response_schema = object_schema(frases=array_schema(object_schema(
            n={"type": "integer", "enum": list(range(1, len(chunk) + 1))},
            tipo=enum_schema(["episodio", "promesa", "ninguna"]),
            tema=STRING_SCHEMA,
            confianza=NUMBER_SCHEMA,
        )))
        response = llm.chat_json(
            SENTENCES_PROMPT,
            f"{describe_episode(episode)}\n\nFrases:\n{numbered_sentences}",
            response_schema,
            max_tokens=2000,
        )
        for classification in response["frases"] if response else []:
            if classification["tipo"] == "ninguna":
                continue
            candidate = chunk[classification["n"] - 1]
            turn, quote = candidate["turno"], center_quote_on_mention(candidate["frase"])
            match_ratio, quote_second = locate_quote(quote, turn["palabras"])
            references.append(
                {
                    "minuto": format_timestamp(turn["inicio"]),
                    "tipo": classification["tipo"],
                    "cita": quote,
                    "descripcion": classification["tema"] or candidate["frase"],
                    "obra_tipo": "ninguno",
                    "titulo": "",
                    "autor": "",
                    "confianza": normalize_confidence(classification["confianza"] or 0.7),
                    "origen": "frases",
                    "coincidencia_cita": round(match_ratio, 2),
                    "segundo": int(quote_second if match_ratio >= 0.8 else turn["inicio"]),
                }
            )
    return references


def verify_references(llm: OllamaClient, episode: dict, transcript: dict, references: list[dict],
                      speaker_names: dict[str, str | None]) -> tuple[list[dict], list[dict]]:
    """Segunda pasada: cada referencia se revisa sola, con su contexto alrededor."""
    turns = transcript["turnos"]
    turn_starts = [turn["inicio"] for turn in turns]
    valid, rejected = [], []
    for reference in references:
        turn_index = max(0, bisect_right(turn_starts, reference["segundo"]) - 1)
        context = "\n".join(
            format_turn(turn, speaker_names) for turn in turns[max(0, turn_index - 2) : turn_index + 3]
        )[-3500:]
        user_prompt = (
            f"{describe_episode(episode)}\n\nContexto de la transcripción:\n{context}\n\n"
            f'Referencia detectada:\n- tipo: {reference["tipo"]}\n- cita: "{reference["cita"]}"\n'
            f'- descripción: {reference["descripcion"]}\n'
            f"- obra_tipo: {reference['obra_tipo']}; título: {reference['titulo'] or '?'}; autor: {reference['autor'] or '?'}"
        )
        verdict = llm.chat_json(VERIFICATION_PROMPT, user_prompt, VERIFICATION_SCHEMA, max_tokens=1000) \
            or {"valida": True, "motivo": "verificación ilegible: se conserva"}
        reference["verificacion"] = verdict["motivo"][:400]
        if not verdict["valida"]:
            reference["motivo_descarte"] = "no pasa la verificación"
            rejected.append(reference)
            continue
        for field in ("tipo", "obra_tipo", "titulo", "autor"):
            reference[field] = verdict.get(field) or reference[field]
        for field in ("titulo", "autor"):
            if is_placeholder(reference[field]):
                reference[field] = ""
        if reference["tipo"] != "obra":
            reference["obra_tipo"] = "ninguno"
        valid.append(reference)
    return valid, rejected


def is_same_mention(first: dict, second: dict) -> bool:
    distance = abs(first["segundo"] - second["segundo"])
    if first["tipo"] == second["tipo"] != "obra" and distance <= 45:
        return True
    return (
        distance <= 90
        and jaccard_similarity(set(normalize_text(first["cita"]).split()), set(normalize_text(second["cita"]).split()))
        >= 0.5
    )


def deduplicate_references(references: list[dict]) -> list[dict]:
    """Las ventanas se solapan: la misma cita puede salir dos veces. Queda la más segura."""
    unique: list[dict] = []
    for reference in sorted(references, key=lambda reference: reference["segundo"]):
        recent_indices = range(max(0, len(unique) - 5), len(unique))
        repeated_index = next((index for index in recent_indices if is_same_mention(unique[index], reference)), None)
        if repeated_index is None:
            unique.append(reference)
        elif reference["confianza"] > unique[repeated_index]["confianza"]:
            unique[repeated_index] = reference
    return unique


def correct_works_from_description(references: list[dict], description: str) -> None:
    """Si la descripción lista la obra ("La Iglesia ortodoxa - Kallistos Ware"), usa su
    título y autor: la transcripción escribe mal los nombres propios."""
    def extract_title_words(title: str) -> set[str]:
        return set(normalize_text(title).split()) - {"la", "el", "los", "las", "de", "del", "y"}

    listed_works = []
    for line in description.splitlines():
        parts = re.split(r"\s+[-–—]\s+", line.strip(), maxsplit=1)
        if len(parts) == 2 and 2 <= len(parts[0]) <= 150 and len(parts[1]) <= 100 and "http" not in line:
            listed_works.append(parts)
    for reference in references:
        if reference["tipo"] != "obra":
            continue
        for title, author in listed_works:
            if jaccard_similarity(extract_title_words(reference["titulo"]), extract_title_words(title)) >= 0.6:
                reference["titulo_transcripcion"], reference["autor_transcripcion"] = (
                    reference["titulo"],
                    reference["autor"],
                )
                reference["titulo"], reference["autor"] = title, author
                break


def remove_repeated_references(references: list[dict]) -> tuple[list[dict], list[dict]]:
    """Tras verificar (que puede cambiar el tipo): repetidas, y «obras podcast» que en
    realidad son la misma mención que un episodio propio a menos de un minuto."""
    unique = deduplicate_references(references)
    removed = [
        reference for reference in references if not any(reference is unique_reference for unique_reference in unique)
    ]
    episode_seconds = [reference["segundo"] for reference in unique if reference["tipo"] != "obra"]
    kept = []
    for reference in unique:
        if reference["obra_tipo"] == "podcast" and any(
            abs(reference["segundo"] - second) <= 60 for second in episode_seconds
        ):
            removed.append(reference)
        else:
            kept.append(reference)
    for reference in removed:
        reference.setdefault("motivo_descarte", "repetida")
    return kept, removed


# ------------------------------------------------------------------ 3. emparejado

def build_search_query(reference: dict) -> str:
    return f"{reference['descripcion']} {reference['titulo']} {reference['cita']}"


QUERY_INSTRUCTION = ("Instruct: Dada la mención de un episodio de un podcast de actualidad internacional, "
                     "encuentra la ficha de ese episodio\nQuery: ")


def match_episode(
    llm: OllamaClient, episode: dict, reference: dict, search_index: EpisodeSearchIndex, query_embedding: list[float]
) -> dict:
    episode_date = episode["publicado_en"]
    is_past_episode = reference["tipo"] == "episodio"  # una referencia apunta atrás; una promesa, adelante

    def is_eligible(candidate: dict) -> bool:
        candidate_date = candidate["publicado_en"] or ""
        return candidate["youtube_id"] != episode["youtube_id"] and (
            candidate_date < episode_date if is_past_episode else candidate_date > episode_date
        )
    candidates = search_index.search(build_search_query(reference), query_embedding, is_eligible)
    if not candidates:
        return {"youtube_id": None, "confianza": 0.0, "motivo": "sin candidatos", "candidatos": []}
    candidate_list = "\n".join(
        f"- {candidate['youtube_id']} ({candidate['publicado_en'] or 'antiguo, sin fecha'}): "
        f"«{candidate['titulo']}». {candidate['resumen'][:300]}"
        for candidate in candidates
    )
    when = "anterior" if is_past_episode else "futuro, que se anuncia"
    user_prompt = (
        f"En el episodio «{episode['titulo']}» ({episode_date}) se menciona un episodio {when} del mismo podcast.\n"
        f'Lo que dicen: "{reference["cita"]}"\nDe qué trata: {reference["descripcion"]}\n\n'
        f'Candidatos:\n{candidate_list}\n\nExplica primero en "motivo", en dos o tres frases, qué candidato encaja y por qué. '
        "Elige un candidato solo si su tema coincide claramente con lo que dicen; si ninguno coincide, o dudas, "
        'responde "ninguno". Es mejor no emparejar que emparejar mal.'
    )
    response_schema = object_schema(
        motivo=STRING_SCHEMA,
        youtube_id=enum_schema([*(candidate["youtube_id"] for candidate in candidates), "ninguno"]),
        confianza=NUMBER_SCHEMA,
    )
    # Si se corta por largo, otra vez pidiendo brevedad.
    decision = (
        llm.chat_json(None, user_prompt, response_schema, max_tokens=1500)
        or llm.chat_json(
            None, user_prompt + '\n\nSé muy breve en "motivo": una frase.', response_schema, max_tokens=1500
        )
        or {"youtube_id": "ninguno", "confianza": 0.0, "motivo": "JSON inválido"}
    )
    chosen_id = decision["youtube_id"] if decision["youtube_id"] != "ninguno" else None
    return {
        "youtube_id": chosen_id,
        "confianza": normalize_confidence(decision["confianza"]) if chosen_id else 0.0,
        "motivo": decision["motivo"][:600],
        "candidatos": [
            {key: candidate[key] for key in ("youtube_id", "titulo", "puntuacion", "bm25", "semantica")}
            for candidate in candidates
        ],
    }


def match_link(llm: OllamaClient, reference: dict, links: list[dict]) -> str | None:
    if not links:
        return None
    options = "\n".join(f"- {link['url']} — {link['titulo'] or 'sin título'}" for link in links)
    user_prompt = (
        f'En un episodio citan esta obra:\nLo que dicen: "{reference["cita"]}"\nTipo: {reference["obra_tipo"]}; '
        f"título: {reference['titulo'] or '?'}; autor: {reference['autor'] or '?'}; de qué trata: {reference['descripcion']}\n\n"
        f"Enlaces de la descripción del episodio:\n{options}\n\n"
        '¿Cuál de los enlaces es esa obra? Responde "ninguno" si no está.'
    )
    response_schema = object_schema(url=enum_schema([*(link["url"] for link in links), "ninguno"]))
    decision = llm.chat_json(None, user_prompt, response_schema, max_tokens=200)
    return decision["url"] if decision and decision["url"] != "ninguno" else None


# ------------------------------------------------------------------ episodio y lote

def analyze_episode(
    llm: OllamaClient, episode: dict, transcript: dict, people: list[dict], search_index: EpisodeSearchIndex
) -> dict:
    timer = StepTimer()
    initial_tokens = dict(llm.tokens)
    with timer.measure("nombres"):
        identification = identify_speakers(llm, episode, transcript, people)
    speaker_names = {label: speaker["nombre"] for label, speaker in identification["hablantes"].items()}
    log(f"  nombres: {speaker_names}")
    with timer.measure("referencias"):
        references, discarded = extract_references(llm, episode, transcript, speaker_names)
        sentence_references = classify_candidate_sentences(llm, episode, transcript, speaker_names)
        references = deduplicate_references(references + sentence_references)
    log(f"  {len(references)} referencias por verificar ({len(sentence_references)} de frases candidatas)")
    with timer.measure("verificacion"):
        references, rejected = verify_references(llm, episode, transcript, references, speaker_names)
        references, repeated = remove_repeated_references(references)
        discarded += rejected + repeated
        correct_works_from_description(references, episode["descripcion"])
    log(f"  {len(references)} referencias tras verificar")
    with timer.measure("emparejado"):
        episode_references = [reference for reference in references if reference["tipo"] != "obra"]
        query_embeddings = llm.embed(
            [QUERY_INSTRUCTION + build_search_query(reference) for reference in episode_references]
        )
        for reference, query_embedding in zip(episode_references, query_embeddings, strict=True):
            reference["episodio"] = match_episode(llm, episode, reference, search_index, query_embedding)
        for reference in references:
            if reference["tipo"] == "obra":
                reference["enlace"] = match_link(llm, reference, episode["enlaces"])
    return {
        "tokens": {key: llm.tokens[key] - initial_tokens[key] for key in initial_tokens},
        "modelo_embeddings": llm.embedding_model_name,
        "youtube_id": episode["youtube_id"],
        "modelo": llm.model_name,
        "version_prompt": PROMPT_VERSION,
        "tiempos": timer.durations,
        "hablantes": identification["hablantes"],
        "errores_validacion_nombres": identification["errores_validacion"],
        "referencias": references,
        "descartadas": discarded,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("batch_dir", metavar="lote", type=Path)
    parser.add_argument(
        "--salida", dest="output_name", metavar="CARPETA", default="analisis",
        help="subcarpeta de salida (para comparar modelos)",
    )
    parser.add_argument(
        "--hasta", dest="deadline", metavar="EPOCH", type=float, default=float("inf"),
        help="no empezar episodios que no acaben antes",
    )
    args = parser.parse_args()

    batch = read_json(args.batch_dir / "lote.json")
    transcripts_dir = args.batch_dir / "salida" / "transcripciones"
    output_dir = args.batch_dir / "salida" / args.output_name
    pending = [
        episode
        for episode in batch["episodios"]
        if (transcripts_dir / f"{episode['youtube_id']}.json").exists()
        and not (output_dir / f"{episode['youtube_id']}.json").exists()
    ]
    log(f"Lote {batch['nombre']}: {len(pending)} episodios por analizar")
    if not pending:
        return

    people = read_json(args.batch_dir / "voces.json")["personas"]
    catalog = read_json(args.batch_dir / "catalogo.json")
    llm = OllamaClient()
    try:
        log(
            f"Modelo {llm.model_name}. Embeddings del catálogo ({len(catalog)} episodios) con {llm.embedding_model_name}"
        )
        search_index = EpisodeSearchIndex(
            catalog, llm.embed([EpisodeSearchIndex.build_document_text(episode) for episode in catalog])
        )
        for episode in pending:
            youtube_id = episode["youtube_id"]
            if time.time() + MIN_SECONDS_PER_EPISODE > args.deadline:
                log("Sin tiempo para más episodios")
                break
            log(f"Analizando {youtube_id}: {episode['titulo']}")
            started_at = time.time()
            try:
                analysis = analyze_episode(
                    llm, episode, read_json(transcripts_dir / f"{youtube_id}.json"), people, search_index
                )
            except Exception:
                save_error_trace(args.batch_dir, youtube_id, "analisis")
                continue
            write_json(output_dir / f"{youtube_id}.json", analysis)
            log(f"Hecho {youtube_id} en {time.time() - started_at:.0f} s: {len(analysis['referencias'])} referencias, "
                f"{len(analysis['descartadas'])} descartadas, tiempos {analysis['tiempos']}")
    finally:
        llm.close()


if __name__ == "__main__":
    main()
