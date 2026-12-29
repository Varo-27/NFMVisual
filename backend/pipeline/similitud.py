"""Comparaciones sin modelo de lenguaje: huellas de voz y búsqueda de episodios."""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .comun import normalize_text

STOPWORDS = set(
    """a al algo ante con contra cual cuando de del desde donde e el ella ellos en entre era es esa
    ese eso esta este esto fue ha han hasta hay la las le les lo los mas me mi muy nada ni no nos
    o para pero por porque que se sea ser si sin sobre son su sus tambien te tiene un una uno unos
    unas y ya yo hoy como episodio episodios hablamos podcast mundo fin orden mundial vez cosa
    hemos hicimos hacer hecho otro otra dia dias""".split()
)


# ---------------------------------------------------------------- voces

# Medido en 5 episodios (estudio y dos directos): una misma persona da 0,82-0,91 y
# personas distintas como mucho 0,57.
VOICE_MATCH_THRESHOLD = 0.7
VOICE_MATCH_MARGIN = 0.05  # lo que tiene que sacarle a la segunda persona más parecida
OUTLIER_THRESHOLD = 0.35  # una huella que se parece menos que esto (mediana) a las demás de su persona sobra


def _to_unit_vectors(vectors) -> np.ndarray:
    vectors = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.where(norms == 0, 1, norms)


def find_closest_voiceprint(voiceprint: list[float], candidates: dict[str, list[float]]) -> tuple[str | None, float]:
    """La etiqueta de la huella más parecida y su similitud coseno."""
    if not candidates:
        return None, 0.0
    labels = list(candidates)
    similarities = _to_unit_vectors([candidates[label] for label in labels]) @ _to_unit_vectors(voiceprint)
    best_index = int(similarities.argmax())
    return labels[best_index], float(similarities[best_index])


def select_representative_voiceprints(
    voiceprints: list[list[float]], reviewed_flags: list[bool], max_count: int = 30
) -> list[list[float]]:
    """Elige hasta max_count huellas de una persona que cubran sus distintas voces.

    Quita las atípicas (seguramente de otra persona colada en el hablante), salvo
    las marcadas en reviewed_flags, que alguien revisó escuchando. Del resto, empieza por la más central
    y va añadiendo la más distinta de las ya elegidas: así entran micros, estudios y
    directos en vez de veinte huellas casi iguales del mismo plató.
    """
    unit_vectors = _to_unit_vectors(voiceprints)
    valid_indices = list(range(len(unit_vectors)))
    if len(unit_vectors) >= 3:
        similarities = unit_vectors @ unit_vectors.T
        np.fill_diagonal(similarities, np.nan)
        median_similarities = np.nanmedian(similarities, axis=1)  # a las demás huellas, sin contarse a sí misma
        valid_indices = [
            index for index in valid_indices if reviewed_flags[index] or median_similarities[index] >= OUTLIER_THRESHOLD
        ]
    unit_vectors = unit_vectors[valid_indices]
    if len(unit_vectors) <= max_count:
        return [voiceprints[index] for index in valid_indices]
    similarities = unit_vectors @ unit_vectors.T
    selected = [int(similarities.mean(axis=1).argmax())]
    closest_similarities = similarities[selected[0]].copy()
    while len(selected) < max_count:
        next_index = int(closest_similarities.argmin())
        selected.append(next_index)
        closest_similarities = np.maximum(closest_similarities, similarities[next_index])
    return [voiceprints[valid_indices[index]] for index in selected]


def propose_names_by_voice(speakers: dict[str, dict], people: list[dict]) -> dict[str, dict]:
    """Empareja cada SPEAKER_XX con la persona de voz más parecida.

    people: [{"nombre": ..., "huellas": [[...256...], ...]}], una huella por episodio
    confirmado. Se toma la más parecida de cada persona, porque la voz cambia con el
    micro y el estudio.

    Una persona solo puede ser un hablante: se asigna por orden de similitud. Devuelve
    {etiqueta: {"nombre", "similitud"}} solo para las que superan el umbral y sacan
    ventaja a la segunda opción.
    """
    labels = [label for label, speaker in speakers.items() if speaker.get("huella")]
    if not labels or not people:
        return {}
    speaker_vectors = _to_unit_vectors([speakers[label]["huella"] for label in labels])
    scores = np.column_stack(
        [(speaker_vectors @ _to_unit_vectors(person["huellas"]).T).max(axis=1) for person in people]
    )

    proposals: dict[str, dict] = {}
    assigned_speakers, assigned_people = set(), set()
    candidate_pairs = (
        (similarity, speaker_index, person_index)
        for (speaker_index, person_index), similarity in np.ndenumerate(scores)
        if similarity >= VOICE_MATCH_THRESHOLD
    )
    for similarity, speaker_index, person_index in sorted(candidate_pairs, reverse=True):
        if speaker_index in assigned_speakers or person_index in assigned_people:
            continue
        other_scores = np.delete(scores[speaker_index], person_index)
        if other_scores.size and similarity - other_scores.max() < VOICE_MATCH_MARGIN:
            continue
        proposals[labels[speaker_index]] = {
            "nombre": people[person_index]["nombre"],
            "similitud": round(float(similarity), 3),
        }
        assigned_speakers.add(speaker_index)
        assigned_people.add(person_index)
    return proposals


# ---------------------------------------------------------------- episodios

def jaccard_similarity(first_words: set, second_words: set) -> float:
    """Proporción de palabras que comparten dos textos (índice de Jaccard)."""
    return len(first_words & second_words) / max(len(first_words | second_words), 1)


def extract_keywords(text: str) -> list[str]:
    return [word for word in normalize_text(text).split() if len(word) > 2 and word not in STOPWORDS]


class EpisodeSearchIndex:
    """Busca episodios del catálogo combinando palabras (BM25) y significado (embeddings).

    BM25 acierta con nombres propios ("Marco Rubio"); los embeddings, cuando la
    mención y el título no comparten palabras ("la sanidad" frente a "sistema
    sanitario"). Se mezclan los dos rankings por fusión recíproca.
    """

    K1, B = 1.4, 0.75  # parámetros habituales de BM25
    RRF_SMOOTHING = 60  # suaviza la fusión de los rankings

    def __init__(self, catalog: list[dict], embeddings: list[list[float]]) -> None:
        self.catalog = catalog
        self.documents = [
            extract_keywords(f"{episode['titulo']} {episode['titulo']} {episode['resumen']}") for episode in catalog
        ]
        self.term_frequencies = [Counter(document) for document in self.documents]
        document_count = len(self.documents)
        document_frequencies = Counter(term for document in self.documents for term in set(document))
        self.inverse_document_frequencies = {
            term: math.log(1 + (document_count - count + 0.5) / (count + 0.5))
            for term, count in document_frequencies.items()
        }
        self.average_length = sum(len(document) for document in self.documents) / max(document_count, 1)
        self.embeddings = _to_unit_vectors(embeddings)

    @staticmethod
    def build_document_text(episode: dict) -> str:
        return f"{episode['titulo']}. {episode['resumen']}"

    def _score_keywords(self, query: str) -> np.ndarray:
        query_terms = set(extract_keywords(query))
        scores = np.zeros(len(self.catalog), dtype=np.float32)
        for index, (frequencies, document) in enumerate(zip(self.term_frequencies, self.documents)):
            for term in query_terms & frequencies.keys():
                frequency = frequencies[term]
                length_factor = 1 - self.B + self.B * len(document) / self.average_length
                scores[index] += (
                    self.inverse_document_frequencies[term]
                    * frequency
                    * (self.K1 + 1)
                    / (frequency + self.K1 * length_factor)
                )
        return scores

    def search(self, query: str, query_embedding: list[float], is_eligible, max_results: int = 6) -> list[dict]:
        eligible = [is_eligible(episode) for episode in self.catalog]
        keyword_scores = self._score_keywords(query)
        semantic_scores = self.embeddings @ _to_unit_vectors(query_embedding)
        fused_scores = np.zeros(len(self.catalog), dtype=np.float32)
        for rank, index in enumerate(
            index for index in np.argsort(-keyword_scores) if eligible[index] and keyword_scores[index] > 0
        ):
            fused_scores[index] += 1 / (self.RRF_SMOOTHING + rank)
        for rank, index in enumerate(index for index in np.argsort(-semantic_scores) if eligible[index]):
            fused_scores[index] += 1 / (self.RRF_SMOOTHING + rank)
        best_indices = [index for index in np.argsort(-fused_scores) if eligible[index]][:max_results]
        return [
            dict(
                self.catalog[index],
                puntuacion=round(float(fused_scores[index]) * 1000, 1),
                bm25=round(float(keyword_scores[index]), 2),
                semantica=round(float(semantic_scores[index]), 3),
            )
            for index in best_indices
        ]


# ---------------------------------------------------------------- citas

def locate_quote(quote: str, words: list[list]) -> tuple[float, float]:
    """Busca la cita en una lista de palabras [inicio, fin, texto].

    Devuelve (proporción de palabras de la cita encontradas en orden en la mejor
    ventana, segundo de inicio). Sirve para descartar citas inventadas y para
    afinar el segundo.
    """
    quote_words = normalize_text(quote).split()
    if not quote_words or not words:
        return 0.0, words[0][0] if words else 0.0
    normalized_words = [normalize_text(word[2]) for word in words]
    best_ratio, best_start = 0.0, words[0][0]
    window_size = len(quote_words) + 4
    anchor_words = set(quote_words[:3])
    for index, first_word in enumerate(normalized_words):
        if first_word not in anchor_words:
            continue
        quote_index = quote_words.index(first_word)  # la cita puede empezar con una palabra mal copiada
        match_count = 0
        for word in normalized_words[index : index + window_size]:
            if quote_index < len(quote_words) and word == quote_words[quote_index]:
                match_count += 1
                quote_index += 1
            elif quote_index + 1 < len(quote_words) and word == quote_words[quote_index + 1]:
                match_count += 1
                quote_index += 2
        ratio = match_count / len(quote_words)
        if ratio > best_ratio:
            best_ratio, best_start = ratio, words[index][0]
            if ratio == 1.0:
                break
    return best_ratio, best_start
