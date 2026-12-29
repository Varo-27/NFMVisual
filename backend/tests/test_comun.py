from __future__ import annotations

import pytest

from backend.pipeline import comun


def test_json_round_trip_leaves_no_temporary_file(tmp_path):
    path = tmp_path / "new" / "data.json"
    comun.write_json(path, {"título": [1, 2]})
    assert path.read_text(encoding="utf-8") == '{"título":[1,2]}'
    assert comun.read_json(path) == {"título": [1, 2]}
    assert [p.name for p in path.parent.iterdir()] == ["data.json"]


@pytest.mark.parametrize(("seconds", "expected"), [(5, "00:05"), (65.9, "01:05"), (3725, "1:02:05")])
def test_timestamp(seconds, expected):
    assert comun.format_timestamp(seconds) == expected


def test_normalized_text_has_no_accents_or_punctuation():
    assert comun.normalize_text("¡Qué ACCIÓN, Muñoz!") == "que accion  munoz"


@pytest.mark.parametrize(("text", "expected"), [
    (None, True), ("", True), ("«Ninguno».", True), ("N/A", True), ("?", True), ("Sin título", True), ("Cónclave", False),
])
def test_placeholder_values_from_the_model(text, expected):
    assert comun.is_placeholder(text) is expected


def test_step_timer_keeps_each_step():
    timer = comun.StepTimer()
    with timer.measure("nombres"):
        pass
    assert list(timer.durations) == ["nombres"]


def test_error_is_left_where_the_orchestrator_looks(tmp_path):
    try:
        raise ValueError("roto")
    except ValueError:
        comun.save_error_trace(tmp_path, "abc", "analisis")
    assert "ValueError: roto" in (tmp_path / "salida" / "errores" / "abc-analisis.txt").read_text()
