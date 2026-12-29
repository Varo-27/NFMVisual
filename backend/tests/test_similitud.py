from __future__ import annotations

import pytest

from backend.pipeline import similitud

ANA, LUIS = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]


def test_closest_voice():
    assert similitud.find_closest_voiceprint([2.0, 0.1, 0.0], {"SPEAKER_00": LUIS, "SPEAKER_01": ANA})[0] == "SPEAKER_01"
    assert similitud.find_closest_voiceprint(ANA, {}) == (None, 0.0)


def test_library_drops_outliers_unless_reviewed():
    voiceprints = [ANA, [0.9, 0.1, 0.0], [0.95, 0.0, 0.1], LUIS]
    assert similitud.select_representative_voiceprints(voiceprints, [False] * 4) == voiceprints[:3]
    assert similitud.select_representative_voiceprints(voiceprints, [False, False, False, True]) == voiceprints


def test_library_keeps_the_most_varied():
    voiceprints = [ANA, [0.99, 0.01, 0.0], [0.7, 0.7, 0.0], [0.98, 0.02, 0.0]]
    chosen = similitud.select_representative_voiceprints(voiceprints, [True] * 4, 2)
    assert len(chosen) == 2
    assert [0.7, 0.7, 0.0] in chosen


def test_library_limit_ignores_the_dropped_outlier():
    distinct = [0.8, 0.0, 0.6]
    chosen = similitud.select_representative_voiceprints(
        [LUIS, ANA, [0.99, 0.01, 0.0], [0.98, 0.02, 0.0], distinct], [False] * 5, 2)
    assert len(chosen) == 2
    assert distinct in chosen and LUIS not in chosen


def test_each_person_is_proposed_for_one_speaker():
    speakers = {"SPEAKER_00": {"huella": ANA}, "SPEAKER_01": {"huella": [0.9, 0.3, 0.0]}, "SPEAKER_02": {"huella": None}}
    people = [{"nombre": "Ana", "huellas": [ANA]}, {"nombre": "Luis", "huellas": [LUIS]}]
    assert similitud.propose_names_by_voice(speakers, people) == {"SPEAKER_00": {"nombre": "Ana", "similitud": 1.0}}
    assert similitud.propose_names_by_voice(speakers, []) == {}


def test_no_proposal_when_two_people_sound_alike():
    people = [{"nombre": "Ana", "huellas": [ANA]}, {"nombre": "Eva", "huellas": [[0.999, 0.01, 0.0]]}]
    assert similitud.propose_names_by_voice({"SPEAKER_00": {"huella": ANA}}, people) == {}


def test_overlap_and_keywords():
    assert similitud.jaccard_similarity({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)
    assert similitud.jaccard_similarity(set(), set()) == 0
    assert similitud.extract_keywords("El episodio de la Guerra en Ucrania") == ["guerra", "ucrania"]


def test_episode_search_filters_and_ranks():
    catalog = [
        {"youtube_id": "a", "titulo": "Marco Rubio", "resumen": "poder"},
        {"youtube_id": "b", "titulo": "Sistema sanitario", "resumen": "hospitales"},
        {"youtube_id": "c", "titulo": "Marco Rubio otra vez", "resumen": ""},
    ]
    index = similitud.EpisodeSearchIndex(catalog, [ANA, LUIS, [0.0, 0.0, 1.0]])
    found = index.search("en la mente de Marco Rubio", ANA, lambda e: e["youtube_id"] != "c")
    assert [e["youtube_id"] for e in found] == ["a", "b"]
    assert found[0]["semantica"] == 1.0
    assert found[0]["bm25"] > 0 == found[1]["bm25"]
    assert similitud.EpisodeSearchIndex.build_document_text(catalog[0]) == "Marco Rubio. poder"


def test_quote_is_located_by_its_words():
    words = [[float(i), i + 0.5, w] for i, w in enumerate("Hoy, como dijo Ana, hicimos uno de Siria.".split())]
    assert similitud.locate_quote("hicimos uno de siria", words) == (1.0, 4.0)
    ratio, start = similitud.locate_quote("hicimos otro uno de Siria", words)
    assert (round(ratio, 2), start) == (0.8, 4.0)
    assert similitud.locate_quote("nada parecido", words) == (0.0, 0.0)
    assert similitud.locate_quote("algo", []) == (0.0, 0.0)
