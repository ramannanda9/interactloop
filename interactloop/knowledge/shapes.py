"""The shape of a piece of knowledge — decides which visual component teaches it."""

from __future__ import annotations

from enum import Enum


class KnowledgeShape(str, Enum):
    STRUCTURE = "structure"  # parts and relationships → interactive graph
    PROCESS = "process"  # ordered steps → step-through flow
    TIMELINE = "timeline"  # change over time → timeline
    QUANTITY = "quantity"  # numbers, trends → chart with sliders
    COMPARISON = "comparison"  # A vs B → side-by-side
    MECHANISM = "mechanism"  # cause → effect → "what if" simulation
    SPATIAL = "spatial"  # where things are → labeled image/diagram
    PROCEDURE = "procedure"  # how to do it → worked example, then "you try"
    DEFINITION = "definition"  # a term → short card with an example
