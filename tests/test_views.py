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


def test_text_keeps_its_lines_and_evens_out_blank_ones() -> None:
    assert clean_say("  Two reasons:\n- cost\n  - rent\n- time\n \n\nThat's it. ") == (
        "Two reasons:\n- cost\n  - rent\n- time\n\nThat's it."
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


# ── trees two levels deep, scatter, share ────────────────────────────────────


def _node(label: str, children=None) -> dict:
    out = {"label": label, "detail": f"About {label}."}
    if children:
        out["children"] = children
    return out


def test_a_tree_goes_two_levels_below_its_items_and_no_further() -> None:
    v = validate_view(
        {
            "type": "tree",
            "root": "Transformer",
            "items": [
                _node("Attention", [_node("Heads", [_node("Q K V")])]),
                _node("Feed-forward", [_node("Experts")]),
            ],
        }
    )
    assert v["items"][0]["children"][0]["children"] == [_node("Q K V")]
    # A third level is dropped, not validated: it can't break the answer.
    deep = {"type": "tree", "items": [_node("a", [_node("b", [_node("c", [_node("d")])])])]}
    assert "children" not in validate_view(deep)["items"][0]["children"][0]["children"][0]
    wide = [_node(f"t{i}", [_node(f"c{i}{k}") for k in range(4)]) for i in range(7)]
    with pytest.raises(ViewError, match="35 nodes; use at most 30"):
        validate_view({"type": "tree", "items": wide})


def test_scatter_points_are_tappable_things_with_two_numbers() -> None:
    v = validate_view(
        {
            "type": "scatter",
            "x_label": "Parameters",
            "y_label": "Score",
            "x_log": True,
            "trend": True,
            "groups": ["Open", "Closed"],
            "points": [
                {**_node("A"), "x": "7e9", "y": 61, "group": "Open"},
                {**_node("B"), "x": 7e10, "y": 70.5, "group": "Closed"},
                {**_node("C"), "x": 4e11, "y": 80, "group": "Open", "junk": 1},
            ],
        }
    )
    assert v["points"][0] == {**_node("A"), "x": 7000000000, "y": 61, "group": "Open"}
    assert v["x_log"] is True and "y_log" not in v and v["trend"] is True
    assert v["groups"] == ["Open", "Closed"]


@pytest.mark.parametrize(
    "change, message",
    [
        ({"points": [{**ITEM, "x": 1, "y": 1}] * 2}, "at least 3"),
        ({"points": [{**ITEM, "x": 1, "y": 1}] * 41}, "at most 40"),
        ({"x_log": True, "points": [{**ITEM, "x": 0, "y": 1}] * 3}, "above 0 on a log axis"),
        ({"groups": ["a"], "points": [{**ITEM, "x": 1, "y": 1, "group": "b"}] * 3}, "group"),
        ({"groups": ["a", "b", "c", "d"]}, "at most 3"),
        ({"points": [{**ITEM, "x": "big", "y": 1}] * 3}, r"points\[0\]\.x must be a number"),
    ],
)
def test_scatter_rejections_say_how_to_fix(change, message) -> None:
    base = {"type": "scatter", "x_label": "x", "y_label": "y"}
    base["points"] = [{**ITEM, "x": i, "y": i} for i in range(3)]
    with pytest.raises(ViewError, match=message):
        validate_view({**base, **change})


def test_share_parts_past_six_fold_into_other_keeping_the_largest() -> None:
    parts = [{**_node(f"p{i}"), "value": v} for i, v in enumerate([5, 40, 3, 20, 10, 8, 7, 2])]
    v = validate_view(
        {
            "type": "share",
            "unit": "$B",
            "bars": [{"label": "FY25", "total": "$95B", "parts": parts}],
        }
    )
    bar = v["bars"][0]
    assert [p["label"] for p in bar["parts"]] == ["p1", "p3", "p4", "p5", "p6", "Other"]
    assert bar["parts"][-1]["value"] == 5 + 3 + 2
    assert bar["parts"][-1]["detail"] == "Together: p0, p2, p7."
    assert bar["total"] == "$95B" and v["unit"] == "$B"


def test_share_without_bars_is_one_whole_and_rejections_say_how_to_fix() -> None:
    parts = [{**ITEM, "value": 1}, {**ITEM, "value": 3}]
    assert validate_view({"type": "share", "parts": parts})["bars"][0]["parts"] == parts
    for change, message in [
        ({"bars": [{"parts": parts}] * 3}, "1-2 wholes"),
        ({"bars": [{"parts": parts[:1]}]}, "at least 2"),
        ({"bars": [{"parts": [{**ITEM, "value": 0}] * 2}]}, "above 0"),
    ]:
        with pytest.raises(ViewError, match=message):
            validate_view({"type": "share", **change})


# ── groups in flow diagrams, and panels ──────────────────────────────────────

STACK = {
    "type": "diagram",
    "kind": "flow",
    "nodes": [
        {"id": "embed", "label": "Embedding", "detail": "Tokens to vectors."},
        {"id": "gdn", "label": "3 x Gated DeltaNet + MoE", "detail": "Linear attention."},
        {"id": "qsa", "label": "Sparse attention + MoE", "detail": "Recall over the window."},
        {"id": "head", "label": "Output head", "detail": "Next-token logits."},
    ],
    "groups": [{"id": "block", "label": "Block", "repeat": 10, "nodes": ["gdn", "qsa"]}],
    "edges": [
        {"from": "embed", "to": "block"},
        {"from": "gdn", "to": "qsa"},
        {"from": "block", "to": "head", "label": "after 10"},
    ],
}


def test_flow_groups_box_nodes_and_edges_can_reach_a_group() -> None:
    v = validate_view(STACK)
    assert v["groups"] == [{"id": "block", "label": "Block", "nodes": ["gdn", "qsa"], "repeat": 10}]
    assert (v["edges"][0]["from"], v["edges"][0]["to"]) == ("embed", "block")
    assert "groups" not in validate_view({**STACK, "groups": [], "edges": []})
    assert (
        "repeat"
        not in validate_view(
            {**STACK, "groups": [{"id": "g", "label": "Stage", "nodes": ["gdn"]}], "edges": []}
        )["groups"][0]
    )


@pytest.mark.parametrize(
    ("groups", "message"),
    [
        ([{"id": "embed", "label": "X", "nodes": ["gdn"]}], "already used"),
        ([{"id": "g", "label": "X", "nodes": ["nope"]}], "not a node id"),
        ([{"id": "g", "label": "X", "nodes": []}], "must list the ids"),
        (
            [
                {"id": "a", "label": "X", "nodes": ["gdn"]},
                {"id": "b", "label": "Y", "nodes": ["gdn"]},
            ],
            "already in another group",
        ),
        ([{"id": "g", "label": "X", "nodes": ["gdn"], "repeat": 1.5}], "whole number"),
        ([{"id": "g", "label": "X", "nodes": ["gdn"], "repeat": 1}], "whole number"),
        ([{"id": "g", "label": "", "nodes": ["gdn"]}], "label is required"),
        ([{"id": f"g{i}", "label": "X", "nodes": []} for i in range(5)], "at most 4"),
    ],
)
def test_bad_groups_say_how_to_fix(groups, message) -> None:
    with pytest.raises(ViewError, match=message):
        validate_view({**STACK, "groups": groups, "edges": []})


def test_only_flow_diagrams_have_groups() -> None:
    v = validate_view({**SEQ, "groups": [{"id": "g", "label": "X", "nodes": ["client"]}]})
    assert "groups" not in v


WALK = [
    {"at": "embed", "note": "Each token becomes a vector."},
    {"at": "gdn", "note": "Mixes in what came before."},
    {"at": "qsa", "note": "Looks back at a few far tokens."},
    {"at": "head", "note": "Scores every next token."},
]


def test_a_walk_plays_a_diagram_through_its_nodes_and_groups() -> None:
    v = validate_view({**STACK, "walk": [*WALK, {"at": "block", "note": "Again, ten times."}]})
    assert [s["at"] for s in v["walk"]] == ["embed", "gdn", "qsa", "head", "block"]
    assert v["walk"][0] == {"at": "embed", "note": "Each token becomes a vector."}
    assert "walk" not in validate_view(STACK)
    # a sequence diagram's messages already play in order
    assert "walk" not in validate_view({**SEQ, "walk": WALK})


@pytest.mark.parametrize(
    ("walk", "message"),
    [
        ([WALK[0]], "2-24 steps"),
        (WALK * 7, "2-24 steps"),
        ("embed, head", "2-24 steps"),
        (
            [WALK[0], {"at": "nowhere", "note": "x"}],
            r"walk\[1\]\.at 'nowhere' is not a node or group",
        ),
        ([WALK[0], {"at": "head"}], r"walk\[1\]\.note"),
        ([WALK[0], {"at": "head", "note": "x" * 141}], r"walk\[1\]\.note"),
    ],
)
def test_bad_walks_say_how_to_fix(walk, message) -> None:
    with pytest.raises(ViewError, match=message):
        validate_view({**STACK, "walk": walk})


NUMBERS = {
    "type": "compare",
    "title": "Numbers",
    "columns": ["Qwen3.5", "Qwen4"],
    "rows": [{"label": "Layers", "cells": ["48", "40"], "detail": "10 blocks of 4."}],
}


def test_panels_show_two_or_three_views_together() -> None:
    v = validate_view({"type": "panels", "title": "Qwen4", "panels": [STACK, NUMBERS]})
    assert [p["type"] for p in v["panels"]] == ["diagram", "compare"]
    assert v["panels"][1]["title"] == "Numbers" and v["title"] == "Qwen4"


@pytest.mark.parametrize(
    ("panels", "message"),
    [
        ([STACK], "2-3 views"),
        ([STACK, NUMBERS, STACK, NUMBERS], "2-3 views"),
        ("nope", "2-3 views"),
        ([STACK, {"type": "panels", "panels": [STACK, NUMBERS]}], "can't hold panels"),
        ([STACK, {**NUMBERS, "columns": []}], r"^panels\[1\]: view.columns"),
    ],
)
def test_bad_panels_say_which_one_and_how_to_fix(panels, message) -> None:
    with pytest.raises(ViewError, match=message):
        validate_view({"type": "panels", "panels": panels})


def test_roundup_keep_whole_headlines_and_move_citations_to_the_detail() -> None:
    headline = "Senate blocks $1.15T defense bill, 56-42, over limits on the war with Iran"
    v = validate_view(
        {
            "type": "roundup",
            "sections": [
                {
                    "title": "US",
                    "items": [
                        {"label": f"{headline} [9]", "detail": "First since 1961.", "when": "Mon"},
                        {"label": "Storms snarl travel [7].", "detail": "Until Friday [7]."},
                    ],
                }
            ],
        }
    )
    lead, second = v["sections"][0]["items"]
    assert lead == {"label": headline, "detail": "First since 1961. [9]", "when": "Mon"}
    assert second == {"label": "Storms snarl travel.", "detail": "Until Friday [7]."}
    # One section may come without the wrapper.
    assert validate_view({"type": "roundup", "items": [ITEM]})["sections"] == [{"items": [ITEM]}]


def test_roundup_rejections_say_which_section() -> None:
    long = {"label": "x" * 121, "detail": "d"}
    with pytest.raises(ViewError, match=r"sections\[1\]: items\[0\].label"):
        validate_view({"type": "roundup", "sections": [{"items": [ITEM]}, {"items": [long]}]})
    with pytest.raises(ViewError, match="1-6 sections"):
        validate_view({"type": "roundup", "sections": [{"items": [ITEM]}] * 7})


def test_roundup_long_dates_end_on_a_word() -> None:
    item = {**ITEM, "when": "Published 14 November 2026, last updated on 3 December"}
    out = validate_view({"type": "roundup", "sections": [{"title": "Findings", "items": [item]}]})
    assert out["sections"][0]["items"][0]["when"] == "Published 14 November 2026, last…"
