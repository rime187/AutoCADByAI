"""sworks-mcp Python SolidWorks 2021-2026 COM runtime (sw_kit)."""

from . import assembly, com_safe, compat, drawing, export, inspect, part, render, runner, session
from .assembly import AssemblyBuilder, MateAssemblyBuilder, Xf
from .drawing import DrawingBuilder
from .part import PartBuilder, SketchContext

__all__ = [
    "AssemblyBuilder",
    "DrawingBuilder",
    "MateAssemblyBuilder",
    "PartBuilder",
    "SketchContext",
    "Xf",
    "assembly",
    "com_safe",
    "compat",
    "drawing",
    "export",
    "inspect",
    "part",
    "render",
    "runner",
    "session",
]
