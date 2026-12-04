"""The view catalog: good payloads normalize, bad ones fail with fixable messages."""

from __future__ import annotations

import pytest

from interactloop.views import (
    ViewError,
    check_formula,
    clean_say,
    evaluate,
    validate_answer,
    validate_view,
)

ITEM = {"label": "Mix", "detail": "Combine the two."}


def test_steps_keep_known_keys_only() -> None:
    v = validate_view({"type": "Steps", "title": "How", "items": [{**ITEM, "junk": 1}], "x": 2})
    assert v == {"type": "steps", "title": "How", "items": [ITEM]}


@pytest.mark.parametrize(
    "view, message",
    [
        ({"type": "poem"}, "view.type must be one of"),
        ({"type": "steps", "items": []}, "non-empty"),
        ({"type": "steps", "items": [ITEM] * 9}, "at most 8"),
        ({"type": "steps", "items": [{"label": "x" * 61, "detail": "d"}]}, "items[0].label"),
        ({"type": "steps", "items": [{"label": "x"}]}, "items[0].detail is required"),
        ({"type": "compare", "columns": ["A"], "rows": [ITEM]}, "2-4"),
        (
            {"type": "compare", "columns": ["A", "B"], "rows": [{**ITEM, "cells": ["1"]}]},
            "exactly 2",
        ),
        ({"type": "timeline", "items": [ITEM]}, "items[0].when"),
    ],
)
def test_rejections_say_what_to_fix(view, message) -> None:
    with pytest.raises(ViewError, match=message.replace("[", r"\[").replace("]", r"\]")):
        validate_view(view)


def test_tree_children_and_compare_cells() -> None:
    tree = validate_view({"type": "tree", "root": "Cell", "items": [{**ITEM, "children": [ITEM]}]})
    assert tree["items"][0]["children"] == [ITEM]
    cmp = validate_view(
        {"type": "compare", "columns": ["A", "B"], "rows": [{**ITEM, "cells": ["1", "2"]}]}
    )
    assert cmp["rows"][0]["cells"] == ["1", "2"]


def test_line_chart_sorts_and_coerces_numbers() -> None:
    v = validate_view(
        {
            "type": "chart",
            "kind": "line",
            "x_label": "Year",
            "y_label": "$",
            "series": [{"name": "A", "points": [[2, "4.5"], [1, 3]]}],
            "notes": [{"x": "2", "label": "Peak", "detail": "Highest."}],
        }
    )
    assert v["series"][0]["points"] == [[1, 3], [2, 4.5]]
    assert v["notes"][0]["x"] == 2


def test_chart_limits() -> None:
    series = [{"name": str(i), "points": [[0, 1], [1, 2]]} for i in range(4)]
    with pytest.raises(ViewError, match="at most 3 series"):
        validate_view({"type": "chart", "x_label": "x", "y_label": "y", "series": series})
    with pytest.raises(ViewError, match="must be a number"):
        validate_view(
            {
                "type": "chart",
                "x_label": "x",
                "y_label": "y",
                "series": [{"name": "a", "points": [["jan", 1], [1, 2]]}],
            }
        )


WHATIF = {
    "type": "whatif",
    "params": [
        {"name": "rate", "label": "Rate", "min": 0, "max": 10, "value": 5, "unit": "%"},
        {"name": "years", "label": "Years", "min": 1, "max": 40, "step": 1, "value": 10},
    ],
    "formula": "1000 * (1 + rate/100) ** years",
    "output": {"label": "Balance", "unit": "$"},
}


def test_whatif_validates_and_evaluates() -> None:
    v = validate_view(WHATIF)
    assert v["params"][0]["step"] == 0.1
    assert evaluate(v["formula"], {"rate": 10, "years": 1}) == pytest.approx(1100)


@pytest.mark.parametrize(
    "formula, message",
    [
        ("__import__('os')", "may only"),
        ("rate.real", "may only"),
        ("speed * 2", "not a param name"),
        ("'a' * 3", "only contain numbers"),
        ("[rate]", "may only"),
        ("sqrt(rate, key=1)", "may only call"),
    ],
)
def test_formula_whitelist(formula, message) -> None:
    with pytest.raises(ViewError, match=message):
        check_formula(formula, {"rate"})


def test_formula_must_hold_over_the_whole_slider_range() -> None:
    with pytest.raises(ViewError, match="fails"):
        validate_view({**WHATIF, "formula": "1000 / (rate - 0)"})  # rate=0 → division by zero
    with pytest.raises(ViewError, match="non-finite|fails"):
        evaluate("10 ** 10 ** 10", {})  # float pow overflows instead of hanging


def test_answer_caps_followups() -> None:
    out = validate_answer({"view": {"type": "cards", "items": [ITEM]}, "followups": list("abcd")})
    assert out["followups"] == ["a", "b", "c"]


def test_items_may_carry_code_with_whitespace_kept() -> None:
    code = "\n\nclass Head(nn.Module):\n\tdef forward(self, x):   \n        return x\n\n"
    v = validate_view({"type": "steps", "items": [{**ITEM, "code": code, "lang": "Python"}]})
    assert v["items"][0]["code"] == (
        "class Head(nn.Module):\n    def forward(self, x):\n        return x"
    )
    assert v["items"][0]["lang"] == "python"
    with pytest.raises(ViewError, match="under 40 lines"):
        validate_view({"type": "steps", "items": [{**ITEM, "code": "x = 1\n" * 41}]})
    with pytest.raises(ViewError, match="must be a string"):
        validate_view({"type": "cards", "items": [{**ITEM, "code": ["x"]}]})


def test_a_view_is_optional_and_answers_may_carry_code() -> None:
    assert validate_answer({}) == {"followups": []}
    out = validate_answer({"code": "x = 1\n", "lang": "Python", "fixes": " /turns/0/view/items/0 "})
    assert out == {
        "code": "x = 1",
        "lang": "python",
        "fixes": "/turns/0/view/items/0",
        "followups": [],
    }
    assert "fixes" not in validate_answer({"fixes": "/turns/0"})  # nothing to fix with


def test_text_keeps_paragraphs_but_not_ragged_whitespace() -> None:
    assert clean_say("  You're right.\n  It isn't  used.\n\n\n Here's the fix. ") == (
        "You're right. It isn't used.\n\nHere's the fix."
    )


def test_long_text_is_kept_and_only_a_runaway_is_cut_at_a_sentence() -> None:
    from interactloop.views import MAX_SAY

    long = " ".join(["This sentence explains one more part of the idea."] * 40)
    assert clean_say(long) == long  # ~2000 chars: a real explanation, untouched
    runaway = " ".join(["Another sentence."] * 1000)
    cut = clean_say(runaway)
    assert len(cut) <= MAX_SAY and cut.endswith("sentence.")


SEQ = {
    "type": "diagram",
    "kind": "sequence",
    "nodes": [
        {"id": "client", "label": "Client", "detail": "Opens the connection."},
        {"id": "server", "label": "Server", "detail": "Listens."},
    ],
    "edges": [
        {"from": "client", "to": "server", "label": "SYN", "detail": "Here's my number."},
        {"from": "server", "to": "client", "label": "SYN-ACK", "detail": "Got it; here's mine."},
    ],
}


def test_diagram_views_validate_kinds_ids_and_edges() -> None:
    v = validate_view(SEQ)
    assert v["kind"] == "sequence" and [e["label"] for e in v["edges"]] == ["SYN", "SYN-ACK"]

    flow = validate_view(
        {
            "type": "diagram",
            "kind": "flow",
            "direction": "lr",
            "nodes": [
                {"id": "a", "label": "Request", "detail": "Comes in."},
                {"id": "b", "label": "Cache", "detail": "Checked first."},
            ],
            "edges": [{"from": "a", "to": "b", "label": "  look up  ", "detail": "dropped"}],
        }
    )
    assert flow["direction"] == "LR" and flow["edges"] == [
        {"from": "a", "to": "b", "label": "look up"}
    ]

    state = validate_view(
        {
            "type": "diagram",
            "kind": "state",
            "nodes": [{"id": "idle", "label": "Idle", "detail": "Waiting."}],
            "edges": [{"from": "[*]", "to": "idle"}, {"from": "idle", "to": "[*]"}],
        }
    )
    assert state["edges"][0] == {"from": "[*]", "to": "idle"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"kind": "mindmap"}, "kind must be one of"),
        ({"edges": []}, "needs edges"),
        (
            {"edges": [{"from": "client", "to": "nobody", "label": "x", "detail": "y"}]},
            "not a node id",
        ),
        (
            {"edges": [{"from": "[*]", "to": "client", "label": "x", "detail": "y"}]},
            "not a node id",
        ),
        ({"edges": [{"from": "client", "to": "server", "label": "SYN"}]}, "detail is required"),
        ({"nodes": [{**SEQ["nodes"][0]}, {**SEQ["nodes"][0]}]}, "used twice"),
        ({"nodes": [{**SEQ["nodes"][0], "id": "1; DROP"}]}, "short identifier"),
    ],
)
def test_diagram_rejections_say_how_to_fix(change, message) -> None:
    with pytest.raises(ViewError, match=message):
        validate_view({**SEQ, **change})
