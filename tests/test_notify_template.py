"""The notification template language."""

from __future__ import annotations

from datetime import date

import pytest
from flaketriage.notify.template import TemplateError, compile_template, render


def test_substitution_filters_and_defaults() -> None:
    assert render("{{ name | upper }}", {"name": "Ada"}) == "ADA"
    assert render("{{ name | lower | trim }}", {"name": "  Ada  "}) == "ada"
    assert render('{{ missing | default("n/a") }}', {}) == "n/a"
    assert render('{{ name | default("n/a") }}', {"name": ""}) == "n/a"
    assert render("{{ name | truncate(4) }}", {"name": "podman"}) == "pod…"
    assert render("{{ name | truncate(10) }}", {"name": "pod"}) == "pod"
    assert render("{{ rate | percent }}", {"rate": 0.125}) == "12.50"
    assert render("{{ rate | percent(0) }}", {"rate": 0.126}) == "13"
    assert render('{{ items | join(", ") }}', {"items": ["a", "b"]}) == "a, b"
    assert render("{{ items | length }}", {"items": ["a", "b"]}) == "2"
    assert render("{{ items | first }}", {"items": ["a", "b"]}) == "a"
    assert render("{{ blob | json }}", {"blob": {"a": 1}}) == '{"a": 1}'
    assert render("{{ when }}", {"when": date(2026, 8, 27)}) == "2026-08-27"
    assert render("{{ flag }}", {"flag": False}) == "false"


def test_if_and_for() -> None:
    template = (
        "{% if count > 1 %}many{% else %}one{% endif %}\n"
        "{% for event in events %}{{ loop.index }}. {{ event.name }}{% if not loop.last %}, {% endif %}"
        "{% endfor %}"
    )
    text = render(template, {"count": 2, "events": [{"name": "a"}, {"name": "b"}]})
    assert text.startswith("many\n")
    assert "1. a, 2. b" in text
    assert render("{% if not name %}empty{% endif %}", {"name": ""}) == "empty"
    assert (
        render('{% if action == "quarantine" %}yes{% endif %}', {"action": "quarantine"}) == "yes"
    )
    assert render('{% if action != "release" %}stay{% endif %}', {"action": "quarantine"}) == "stay"
    assert render("{% for event in missing %}x{% endfor %}", {}) == ""


def test_whitespace_control_and_escape() -> None:
    assert render("{{ name -}} ,", {"name": "Ada"}) == "Ada,"
    assert render("x {{- name }}", {"name": "Ada"}) == "xAda"
    escaped = render(
        "{{ name }}", {"name": "a<b&c>"}, escape=lambda value: value.replace("&", "&amp;")
    )
    assert escaped == "a<b&amp;c>"


def test_errors_name_the_problem() -> None:
    with pytest.raises(TemplateError, match="unknown name"):
        render("{{ missing }}", {})
    with pytest.raises(TemplateError, match="unknown filter"):
        compile_template("{{ name | nope }}")
    with pytest.raises(TemplateError, match="unclosed"):
        compile_template("{{ name")
    with pytest.raises(TemplateError, match="unexpected"):
        compile_template("{% endif %}")
    with pytest.raises(TemplateError, match="unclosed"):
        compile_template("{% if name %}yes")
    with pytest.raises(TemplateError, match="not a list"):
        render("{% for item in name %}{{ item }}{% endfor %}", {"name": "ada"})
    with pytest.raises(TemplateError, match="reserved|cannot bind"):
        compile_template("{% for loop in items %}{% endfor %}")
    with pytest.raises(TemplateError, match="longer than"):
        compile_template("x" * 64_001)
    with pytest.raises(TemplateError, match="join needs a list"):
        render('{{ name | join(", ") }}', {"name": "ada"})
    with pytest.raises(TemplateError, match="truncate"):
        compile_template('{{ name | truncate("nope") }}')
