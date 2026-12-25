"""Chart builder: model supplies type + data + source, code draws the SVG."""

from __future__ import annotations

import pytest

from services.charts import ChartError, ChartSpec, build_chart


def test_bar_chart_renders_labels_values_and_source():
    spec = ChartSpec(
        kind="bar",
        title="Custo por kWp",
        labels=["2022", "2023", "2024"],
        values=[5.0, 4.2, 3.8],
        unit="R$ mil",
        source_id="S1",
        source_url="https://exemplo.local/custos",
    )
    svg = build_chart(spec)
    assert svg.startswith("<svg")
    for label in ("2022", "2023", "2024"):
        assert label in svg
    assert "R$ mil" in svg
    assert "https://exemplo.local/custos" in svg
    assert "5" in svg and "3.8" in svg


def test_line_and_pie_kinds_are_supported():
    for kind in ("line", "pie"):
        svg = build_chart(
            ChartSpec(
                kind=kind,
                title="Série",
                labels=["a", "b"],
                values=[1.0, 2.0],
                source_id="S1",
                source_url="https://exemplo.local/a",
            )
        )
        assert "<svg" in svg


def test_length_mismatch_is_rejected():
    with pytest.raises(ChartError):
        build_chart(
            ChartSpec(kind="bar", title="x", labels=["a", "b"], values=[1.0], source_id="S1", source_url="https://x")
        )


def test_non_numeric_or_non_finite_values_are_rejected():
    with pytest.raises(ChartError):
        build_chart(
            ChartSpec(kind="bar", title="x", labels=["a"], values=[float("nan")], source_id="S1", source_url="https://x")
        )


def test_unknown_kind_is_rejected():
    with pytest.raises(ChartError):
        ChartSpec(kind="scatter", title="x", labels=["a"], values=[1.0], source_id="S1", source_url="https://x")


def test_source_is_mandatory():
    with pytest.raises(ChartError):
        ChartSpec(kind="bar", title="x", labels=["a"], values=[1.0], source_id="", source_url="https://x")
