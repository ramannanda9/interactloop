"""The fixed view catalog: what an answer can look like, and the rules it must pass.

The model picks a view type and fills its data; it never invents layout. Every view is
normalized here (unknown keys dropped, text trimmed) or rejected with a message the
model can act on when it retries. The client renders exactly these shapes.

Tappable things (steps, events, rows, parts, cards, roundup findings, chart notes, scatter points, the
parts of a share) all share one shape:
{"label": short, "detail": 1-2 sentences}. Tapping shows the detail; "go deeper" asks
for a nested answer that is stored in the item's "more" list. An answer may also have
no view at all: text, and optionally a code block.
"""

from __future__ import annotations

import ast
import math
import re
from typing import Any

VIEW_TYPES = (
    "steps", "timeline", "compare", "tree", "chart", "scatter", "share", "whatif", "diagram",
    "roundup", "cards", "panels",
)  # fmt: skip
DIAGRAM_KINDS = ("flow", "sequence", "state")

MAX_LABEL = 60
MAX_HEADLINE = 120  # a roundup's label says the finding itself, not a name for it
MAX_DETAIL = 320
MAX_SAY = 6000  # a safety bound, not a style rule: length is the model's call
MAX_ITEMS = 8
MAX_SECTIONS = 6  # of a roundup: a country or a subject each
MAX_COMMANDS = 2  # suggested for the person to run in their folder
MAX_FOLLOWUPS = 3
MAX_CONCEPTS = 4  # ideas an answer explained, for memory across conversations
MAX_SERIES = 3  # categorical palette validates all-pairs for 3 slots
MAX_POINTS = 60
MAX_CODE_LINES = 40
MAX_CODE_CHARS = 2400
MAX_TREE_NODES = 30  # every node of a tree, both levels of children included
MIN_SCATTER = 3
MAX_SCATTER = 40
MAX_SHARE_BARS = 2  # one whole, or two to compare (2000 vs 2025)
MAX_PARTS = 6  # more than this fold into "Other"
MAX_NODES = 12
MAX_EDGES = 16
MAX_GROUPS = 4  # boxes around nodes in a flow diagram ("block x10")
MAX_REPEAT = 10_000
MIN_WALK, MAX_WALK = 2, 24  # steps a played diagram goes through ("a token's trip")
MAX_NOTE = 140
MIN_PANELS, MAX_PANELS = 2, 3  # views shown together in one answer
STATE_ENDS = "[*]"  # a state diagram's start/end marker, allowed as an edge's from/to


class ViewError(ValueError):
    """A view the client could not render faithfully."""


# ── public ────────────────────────────────────────────────────────────────────


def validate_answer(data: dict[str, Any]) -> dict[str, Any]:
    """`{"view"?, "code"?, "lang"?, "fixes"?, "followups"?, "commands"?, "concepts"?}` →
    normalized copy, or ViewError.

    A view is optional: talk when talking is enough. `code` is a snippet shown under the
    text; `fixes` names the earlier code it corrects (a state path, checked by the caller).
    """
    if not isinstance(data, dict):
        raise ViewError("expected a JSON object")
    out: dict[str, Any] = {}
    if data.get("view") is not None:
        out["view"] = validate_view(data["view"])
    if data.get("code"):
        out["code"] = _code(data["code"], "code")
        if data.get("lang"):
            out["lang"] = _opt_text(data["lang"], 20).lower()
        if isinstance(data.get("fixes"), str) and data["fixes"].strip():
            out["fixes"] = data["fixes"].strip()[:200]
    out["followups"] = [
        _text(f, "followup", 90) for f in (data.get("followups") or []) if str(f).strip()
    ][:MAX_FOLLOWUPS]
    commands = [
        str(c).strip().removeprefix("!").removeprefix("$").strip()
        for c in (data.get("commands") or [])
        if isinstance(c, str)
    ]
    # Suggestions only: one line each, shown for the person to run with "!".
    commands = [c for c in commands if c and "\n" not in c and len(c) <= 200][:MAX_COMMANDS]
    if commands:
        out["commands"] = commands
    if concepts := _concepts(data.get("concepts")):
        out["concepts"] = concepts
    built_on = [str(b).strip()[:60] for b in data.get("built_on") or [] if isinstance(b, str)]
    if built_on := [b for b in built_on if b][:MAX_CONCEPTS]:
        out["built_on"] = built_on  # names from FAMILIAR; the caller keeps only real ones
    return out


def _concepts(raw: Any) -> list[dict[str, Any]]:
    """The ideas an answer explained, for memory: name and summary, with the other names
    it goes by ("aka") and the broad subject it belongs to ("topic") when given. Never a
    reason to reject the answer, so anything malformed is just left out."""
    out: list[dict[str, Any]] = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        name = _one_line(c.get("name"), 60)
        if not name or name.lower() in {o["name"].lower() for o in out}:
            continue
        idea: dict[str, Any] = {"name": name, "summary": _one_line(c.get("summary"), 160)}
        aka = c.get("aka")
        if isinstance(aka, list) and (names := [n for a in aka if (n := _one_line(a, 60))]):
            idea["aka"] = names[:8]
        if topic := _one_line(c.get("topic"), 60):
            idea["topic"] = topic
        out.append(idea)
    return out[:MAX_CONCEPTS]


def _one_line(value: Any, limit: int) -> str:
    """A short string on one line, or "" for anything that isn't one."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def validate_view(view: Any, *, nested: bool = False) -> dict[str, Any]:
    if not isinstance(view, dict):
        raise ViewError('"view" must be an object with a "type"')
    if nested and str(view.get("type", "")).strip().lower() == "panels":
        raise ViewError("a panel can't hold panels: put every view in the one panels list")
    kind = str(view.get("type", "")).strip().lower()
    if kind not in _VALIDATORS:
        raise ViewError(f"view.type must be one of {', '.join(VIEW_TYPES)}; got {kind!r}")
    out = _VALIDATORS[kind](view)
    out["type"] = kind
    if view.get("title"):
        out["title"] = _text(view["title"], "view.title", 80)
    return out


def clean_say(text: str) -> str:
    """The streamed text as the model wrote it, bounded. Its lines stay: they make the
    lists the page draws (web/src/lib/markdown.ts). Only blank lines are evened out."""
    text = re.sub(r"\n\s*\n", "\n\n", text.strip())
    if not text:
        raise ViewError("the answer text before the marker is empty")
    if len(text) <= MAX_SAY:
        return text
    cut = text[:MAX_SAY]  # end on a sentence, never mid-word
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("\n\n"))
    return cut[: end + 1].rstrip() if end > MAX_SAY // 2 else cut.rsplit(" ", 1)[0] + "…"


# ── per-type validators ───────────────────────────────────────────────────────


def _items(
    view: dict,
    key: str = "items",
    *,
    extra=None,
    nested: int = 0,
    limit: int = MAX_ITEMS,
    max_label: int = MAX_LABEL,
) -> list[dict]:
    """Tappable items under view[key]. `nested`: how many levels of "children" each may
    have below it (a tree: 2)."""
    raw = view.get(key)
    if not isinstance(raw, list) or not raw:
        raise ViewError(f"view.{key} must be a non-empty list")
    if len(raw) > limit:
        raise ViewError(f"view.{key} has {len(raw)} entries; use at most {limit}")
    out = []
    for i, it in enumerate(raw):
        where = f"{key}[{i}]"
        if not isinstance(it, dict):
            raise ViewError(f"{where} must be an object")
        item = {
            "label": _text(it.get("label"), f"{where}.label", max_label),
            "detail": _text(it.get("detail"), f"{where}.detail", MAX_DETAIL),
        }
        if it.get("code"):
            item["code"] = _code(it["code"], f"{where}.code")
            if it.get("lang"):
                item["lang"] = _opt_text(it["lang"], 20).lower()
        if extra:
            item.update(extra(it, where))
        if nested and it.get("children"):
            item["children"] = _items(it, "children", nested=nested - 1)
        out.append(item)
    return out


def _steps(view: dict) -> dict:
    return {"items": _items(view)}


def _timeline(view: dict) -> dict:
    return {
        "items": _items(view, extra=lambda it, w: {"when": _text(it.get("when"), f"{w}.when", 30)})
    }


def _cards(view: dict) -> dict:
    return {"items": _items(view)}


def _roundup(view: dict) -> dict:
    """Separate findings or developments (the news, what's new, what studies say), in
    sections, the most important first. A source isn't a field: the page takes it from the
    [n] its detail cites, so it can't be made up."""
    raw = view.get("sections")
    if raw is None and view.get("items"):  # one section, written without "sections"
        raw = [{"items": view["items"]}]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SECTIONS:
        raise ViewError(f"view.sections must list 1-{MAX_SECTIONS} sections, each with items")

    def when(it: dict, where: str) -> dict:
        return {"when": text} if (text := _clip(_opt_text(it.get("when"), 200), 40)) else {}

    sections = []
    for i, sec in enumerate(raw):
        if not isinstance(sec, dict):
            raise ViewError(f"sections[{i}] must be an object")
        try:
            items = _items(sec, extra=when, max_label=MAX_HEADLINE)
        except ViewError as exc:
            raise ViewError(f"sections[{i}]: {exc}") from None
        for it in items:
            _cite_in_detail(it)
        title = _clip(_opt_text(sec.get("title"), 200), 60)
        sections.append({**({"title": title} if title else {}), "items": items})
    return {"sections": sections}


_CITES = re.compile(r"\s*\[(\d{1,2})\]")


def _cite_in_detail(item: dict) -> None:
    """A headline is a button, so it can't hold links: its [n] move to the detail."""
    moved = [n for n in _CITES.findall(item["label"]) if f"[{n}]" not in item["detail"]]
    item["label"] = _CITES.sub("", item["label"]).strip() or item["label"]
    if moved:
        item["detail"] += " " + "".join(f"[{n}]" for n in moved)


def _tree(view: dict) -> dict:
    out = {"items": _items(view, nested=2)}
    total = _count_nodes(out["items"])
    if total > MAX_TREE_NODES:
        raise ViewError(f"the tree has {total} nodes; use at most {MAX_TREE_NODES} in all")
    if view.get("root"):
        out["root"] = _text(view["root"], "view.root", MAX_LABEL)
    return out


def _compare(view: dict) -> dict:
    cols = view.get("columns")
    if not isinstance(cols, list) or not 2 <= len(cols) <= 4:
        raise ViewError("view.columns must list 2-4 things being compared")
    columns = [_text(c, f"columns[{i}]", 40) for i, c in enumerate(cols)]

    def cells(it: dict, where: str) -> dict:
        raw = it.get("cells")
        if not isinstance(raw, list) or len(raw) != len(columns):
            raise ViewError(
                f"{where}.cells must have exactly {len(columns)} entries (one per column)"
            )
        return {"cells": [_text(c, f"{where}.cells", 120) for c in raw]}

    return {"columns": columns, "rows": _items(view, "rows", extra=cells)}


def _chart(view: dict) -> dict:
    kind = str(view.get("kind", "line")).lower()
    if kind not in ("line", "bar"):
        raise ViewError('view.kind must be "line" or "bar"')
    raw = view.get("series")
    if not isinstance(raw, list) or not raw:
        raise ViewError("view.series must be a non-empty list")
    if len(raw) > MAX_SERIES:
        raise ViewError(f"view.series: at most {MAX_SERIES} series")
    series = []
    for i, s in enumerate(raw):
        where = f"series[{i}]"
        if not isinstance(s, dict):
            raise ViewError(f"{where} must be an object")
        pts = s.get("points")
        if not isinstance(pts, list) or not 2 <= len(pts) <= MAX_POINTS:
            raise ViewError(f"{where}.points must have 2-{MAX_POINTS} [x, y] pairs")
        points = []
        for p in pts:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                raise ViewError(f"{where}.points entries must be [x, y]")
            x, y = p
            if kind == "line":
                x = _num(x, f"{where} x")
            else:
                x = _text(x, f"{where} x", 30)
            points.append([x, _num(y, f"{where} y")])
        if kind == "line":
            points.sort(key=lambda p: p[0])
        series.append({"name": _text(s.get("name"), f"{where}.name", 40), "points": points})
    out = {
        "kind": kind,
        "x_label": _text(view.get("x_label"), "view.x_label", 40),
        "y_label": _text(view.get("y_label"), "view.y_label", 40),
        "series": series,
    }
    if view.get("notes"):
        out["notes"] = _items(view, "notes", extra=lambda it, w: {"x": it.get("x")})
        for n in out["notes"]:
            n["x"] = _num(n["x"], "notes.x") if kind == "line" else _text(n["x"], "notes.x", 30)
    return out


def _count_nodes(items: list[dict]) -> int:
    return sum(1 + _count_nodes(it.get("children") or []) for it in items)


def _scatter(view: dict) -> dict:
    """Things placed by two numbers, to show how they relate. Each point is a tappable
    item (it's a thing with a name), optionally in one of up to 3 groups."""
    groups = [_text(g, f"groups[{i}]", 40) for i, g in enumerate(view.get("groups") or [])]
    if len(groups) > MAX_SERIES:
        raise ViewError(f"view.groups: at most {MAX_SERIES}")
    logs = {axis: bool(view.get(f"{axis}_log")) for axis in ("x", "y")}

    def place(it: dict, where: str) -> dict:
        out: dict[str, Any] = {}
        for axis in ("x", "y"):
            value = _num(it.get(axis), f"{where}.{axis}")
            if logs[axis] and value <= 0:
                raise ViewError(f"{where}.{axis} must be above 0 on a log axis")
            out[axis] = value
        if groups:
            group = str(it.get("group") or "").strip()
            if group not in groups:
                raise ViewError(f"{where}.group must be one of {groups}")
            out["group"] = group
        return out

    points = _items(view, "points", extra=place, limit=MAX_SCATTER)
    if len(points) < MIN_SCATTER:
        raise ViewError(f"view.points: at least {MIN_SCATTER}, or it isn't a relationship")
    out: dict[str, Any] = {
        "x_label": _text(view.get("x_label"), "view.x_label", 40),
        "y_label": _text(view.get("y_label"), "view.y_label", 40),
        "points": points,
    }
    if groups:
        out["groups"] = groups
    out.update({f"{axis}_log": True for axis, on in logs.items() if on})
    if view.get("trend"):
        out["trend"] = True
    return out


def _share(view: dict) -> dict:
    """How a whole splits into parts: one bar, or two to compare. Parts past MAX_PARTS
    fold into "Other" (the largest are kept), so a bar stays readable."""
    raw = view.get("bars")
    if isinstance(raw, list) and raw and not isinstance(raw[0], dict):
        raw = None
    if raw is None and view.get("parts"):  # one whole, written without "bars"
        raw = [{"label": view.get("label") or "", "parts": view["parts"]}]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SHARE_BARS:
        raise ViewError(f"view.bars must list 1-{MAX_SHARE_BARS} wholes, each with parts")
    bars = []
    for i, bar in enumerate(raw):
        where = f"bars[{i}]"
        if not isinstance(bar, dict):
            raise ViewError(f"{where} must be an object")

        def amount(it: dict, w: str) -> dict:
            value = _num(it.get("value"), f"{w}.value")
            if value <= 0:
                raise ViewError(f"{w}.value must be above 0")
            return {"value": value}

        parts = _items(bar, "parts", extra=amount, limit=MAX_PARTS * 3)
        if len(parts) < 2:
            raise ViewError(f"{where}.parts: at least 2, or there's nothing to split")
        if len(parts) > MAX_PARTS:
            parts.sort(key=lambda p: -p["value"])
            rest = parts[MAX_PARTS - 1 :]
            names = ", ".join(p["label"] for p in rest)
            parts = parts[: MAX_PARTS - 1] + [
                {
                    "label": "Other",
                    "detail": _clip(f"Together: {names}.", MAX_DETAIL),
                    "value": _num(sum(p["value"] for p in rest), "other"),
                }
            ]
        out = {"label": _opt_text(bar.get("label"), 40), "parts": parts}
        if bar.get("total"):
            out["total"] = _text(bar["total"], f"{where}.total", 40)
        bars.append(out)
    return {"unit": _opt_text(view.get("unit"), 12), "bars": bars}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


_FUNCS = {"min", "max", "abs", "sqrt", "exp", "log", "pow", "round"}
_IDENT = re.compile(r"^[a-z][a-z0-9_]{0,23}$")


def _whatif(view: dict) -> dict:
    raw = view.get("params")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 4:
        raise ViewError("view.params must list 1-4 adjustable inputs")
    params, env = [], {}
    for i, p in enumerate(raw):
        where = f"params[{i}]"
        if not isinstance(p, dict):
            raise ViewError(f"{where} must be an object")
        name = str(p.get("name", "")).strip()
        if not _IDENT.match(name) or name in _FUNCS:
            raise ViewError(f"{where}.name must be a short snake_case identifier")
        lo, hi = _num(p.get("min"), f"{where}.min"), _num(p.get("max"), f"{where}.max")
        if not lo < hi:
            raise ViewError(f"{where}: min must be below max")
        value = _num(p.get("value", lo), f"{where}.value")
        step = _num(p.get("step", (hi - lo) / 100), f"{where}.step")
        if step <= 0:
            raise ViewError(f"{where}.step must be positive")
        params.append(
            {
                "name": name,
                "label": _text(p.get("label"), f"{where}.label", MAX_LABEL),
                "min": lo,
                "max": hi,
                "step": step,
                "value": min(max(value, lo), hi),
                "unit": _opt_text(p.get("unit"), 12),
            }
        )
        env[name] = params[-1]["value"]
    formula = str(view.get("formula", "")).strip()
    check_formula(formula, set(env))
    for p in params:  # the formula must evaluate across each slider's whole range
        for v in (p["min"], p["max"]):
            evaluate(formula, {**env, p["name"]: v})
    out = view.get("output") or {}
    return {
        "params": params,
        "formula": formula,
        "output": {
            "label": _text(out.get("label"), "output.label", MAX_LABEL),
            "unit": _opt_text(out.get("unit"), 12),
        },
        "insight": _opt_text(view.get("insight"), MAX_DETAIL),
    }


def _diagram(view: dict) -> dict:
    """Nodes and edges only; the client writes the Mermaid source, so a diagram can't fail
    to parse. Flow and state diagrams are explored by their nodes, sequence diagrams by
    their messages (edges), so those need a detail each."""
    kind = str(view.get("kind", "")).strip().lower()
    if kind not in DIAGRAM_KINDS:
        raise ViewError(f"view.kind must be one of {', '.join(DIAGRAM_KINDS)}; got {kind!r}")
    ids: set[str] = set()

    def node_id(it: dict, where: str) -> dict:
        nid = str(it.get("id", "")).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,29}", nid):
            raise ViewError(f"{where}.id must be a short identifier (letters, digits, _)")
        if nid in ids:
            raise ViewError(f"{where}.id {nid!r} is used twice")
        ids.add(nid)
        return {"id": nid}

    nodes = _items(view, "nodes", extra=node_id, limit=MAX_NODES)
    groups = _groups(view, ids) if kind == "flow" else []
    ids |= {g["id"] for g in groups}  # an edge may enter or leave a whole group
    raw = view.get("edges") or []
    if not isinstance(raw, list) or len(raw) > MAX_EDGES:
        raise ViewError(f"view.edges must be a list of at most {MAX_EDGES}")
    if kind == "sequence" and not raw:
        raise ViewError("a sequence diagram needs edges: the messages, in order")
    ends = {STATE_ENDS} if kind == "state" else set()
    edges = []
    for i, e in enumerate(raw):
        where = f"edges[{i}]"
        if not isinstance(e, dict):
            raise ViewError(f"{where} must be an object")
        edge: dict[str, Any] = {}
        for end in ("from", "to"):
            ref = str(e.get(end, "")).strip()
            if ref not in ids | ends:
                raise ViewError(f"{where}.{end} {ref!r} is not a node id")
            edge[end] = ref
        if kind == "sequence":  # messages are what you tap in a sequence diagram
            edge["label"] = _text(e.get("label"), f"{where}.label", MAX_LABEL)
            edge["detail"] = _text(e.get("detail"), f"{where}.detail", MAX_DETAIL)
        elif e.get("label"):
            edge["label"] = _text(e["label"], f"{where}.label", 40)
        edges.append(edge)
    out: dict[str, Any] = {"kind": kind, "nodes": nodes, "edges": edges}
    if kind == "flow":
        out["direction"] = "LR" if str(view.get("direction", "")).upper() == "LR" else "TD"
        if groups:
            out["groups"] = groups
    if kind != "sequence" and view.get("walk"):  # a sequence diagram already plays in order
        out["walk"] = _walk(view["walk"], ids)
    return out


def _walk(raw: Any, ids: set[str]) -> list[dict]:
    """The order a flow or state diagram is played in: each step lights a node or group and
    says what happens there. Steps inside a repeated group play that block's passes."""
    if not isinstance(raw, list) or not MIN_WALK <= len(raw) <= MAX_WALK:
        raise ViewError(f"view.walk must list {MIN_WALK}-{MAX_WALK} steps")
    steps = []
    for i, st in enumerate(raw):
        where = f"walk[{i}]"
        if not isinstance(st, dict):
            raise ViewError(f"{where} must be an object")
        at = str(st.get("at", "")).strip()
        if at not in ids:
            raise ViewError(f"{where}.at {at!r} is not a node or group id")
        steps.append({"at": at, "note": _text(st.get("note"), f"{where}.note", MAX_NOTE)})
    return steps


def _groups(view: dict, node_ids: set[str]) -> list[dict]:
    """Boxes around nodes in a flow diagram: a stage, a layer, a block repeated N times.
    One level, and a node is in at most one box."""
    raw = view.get("groups") or []
    if not isinstance(raw, list) or len(raw) > MAX_GROUPS:
        raise ViewError(f"view.groups must be a list of at most {MAX_GROUPS}")
    out: list[dict] = []
    placed: set[str] = set()
    for i, g in enumerate(raw):
        where = f"groups[{i}]"
        if not isinstance(g, dict):
            raise ViewError(f"{where} must be an object")
        gid = str(g.get("id", "")).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,29}", gid):
            raise ViewError(f"{where}.id must be a short identifier (letters, digits, _)")
        if gid in node_ids or gid in {o["id"] for o in out}:
            raise ViewError(f"{where}.id {gid!r} is already used by a node or group")
        members = g.get("nodes")
        if not isinstance(members, list) or not members:
            raise ViewError(f"{where}.nodes must list the ids of the nodes inside it")
        members = [str(m).strip() for m in members]
        for m in members:
            if m not in node_ids:
                raise ViewError(f"{where}.nodes: {m!r} is not a node id")
            if m in placed:
                raise ViewError(f"{where}.nodes: {m!r} is already in another group")
            placed.add(m)
        group: dict[str, Any] = {
            "id": gid,
            "label": _text(g.get("label"), f"{where}.label", 40),
            "nodes": members,
        }
        if g.get("repeat") is not None:
            n = _num(g["repeat"], f"{where}.repeat")
            if not (isinstance(n, int) and 2 <= n <= MAX_REPEAT):
                raise ViewError(f"{where}.repeat must be a whole number from 2 (omit it for 1)")
            group["repeat"] = n
        out.append(group)
    return out


def _panels(view: dict) -> dict:
    """Two or three views shown together, for an answer with more than one shape: an
    architecture's layout (diagram), its numbers (compare) and its trade-off (whatif)."""
    raw = view.get("panels")
    if not isinstance(raw, list) or not MIN_PANELS <= len(raw) <= MAX_PANELS:
        raise ViewError(f"view.panels must list {MIN_PANELS}-{MAX_PANELS} views")
    panels = []
    for i, p in enumerate(raw):
        try:
            panels.append(validate_view(p, nested=True))
        except ViewError as exc:
            raise ViewError(f"panels[{i}]: {exc}") from None
    return {"panels": panels}


_VALIDATORS = {
    "steps": _steps,
    "timeline": _timeline,
    "compare": _compare,
    "tree": _tree,
    "chart": _chart,
    "scatter": _scatter,
    "share": _share,
    "whatif": _whatif,
    "diagram": _diagram,
    "roundup": _roundup,
    "cards": _cards,
    "panels": _panels,
}


# ── formulas (what-if) ───────────────────────────────────────────────────────

_ALLOWED_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.Call,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.Pow,
    ast.USub,
    ast.UAdd,
)


def check_formula(formula: str, names: set[str]) -> None:
    """Arithmetic over the params and a few math functions — nothing else. The client
    evaluates the same expression, so it must stay inside this whitelist."""
    if not formula or len(formula) > 200:
        raise ViewError("view.formula must be a short arithmetic expression")
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError:
        raise ViewError(f"view.formula is not a valid expression: {formula!r}") from None
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise ViewError(f"view.formula may only use + - * / ** and {sorted(_FUNCS)}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ViewError("view.formula may only contain numbers")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS or node.keywords:
                raise ViewError(f"view.formula may only call {sorted(_FUNCS)}")
        elif isinstance(node, ast.Name) and node.id not in names | _FUNCS:
            raise ViewError(f"view.formula uses {node.id!r}, which is not a param name")


_FUNC_IMPL = {
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "sqrt": math.sqrt,
    "exp": math.exp,
    "log": math.log,
    "pow": math.pow,
}
_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Pow: math.pow,  # float pow: overflows fast instead of building a huge int
}


def evaluate(formula: str, env: dict[str, float]) -> float:
    """Walk the (already checked) expression with floats. No eval()."""

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            return float(env[node.id])
        if isinstance(node, ast.UnaryOp):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp):
            return _BINOPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.Call):
            return float(_FUNC_IMPL[node.func.id](*(ev(a) for a in node.args)))
        raise ViewError("view.formula contains something other than arithmetic")

    try:
        value = ev(ast.parse(formula, mode="eval"))
    except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
        raise ViewError(f"view.formula fails at {env}: {exc}") from None
    if not math.isfinite(value):
        raise ViewError(f"view.formula gives a non-finite result at {env}")
    return value


# ── helpers ───────────────────────────────────────────────────────────────────


def _text(value: Any, where: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    if not text:
        raise ViewError(f"{where} is required")
    if len(text) > limit:
        raise ViewError(f"{where} is {len(text)} characters; keep it under {limit}")
    return text


def _opt_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _code(value: Any, where: str) -> str:
    """Code keeps its whitespace; only trailing blank lines and tabs are tidied."""
    if not isinstance(value, str):
        raise ViewError(f"{where} must be a string")
    code = value.replace("\t", "    ").rstrip()
    code = "\n".join(line.rstrip() for line in code.strip("\n").splitlines())
    if not code:
        raise ViewError(f"{where} is empty")
    lines = code.count("\n") + 1
    if lines > MAX_CODE_LINES or len(code) > MAX_CODE_CHARS:
        raise ViewError(
            f"{where} is {lines} lines; keep each snippet under {MAX_CODE_LINES} lines "
            "(split it across items)"
        )
    return code


def _num(value: Any, where: str) -> float:
    if isinstance(value, bool):
        raise ViewError(f"{where} must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ViewError(f"{where} must be a number") from None
    if not math.isfinite(num):
        raise ViewError(f"{where} must be finite")
    return int(num) if num.is_integer() and abs(num) < 1e15 else num
