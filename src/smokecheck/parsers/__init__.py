"""Parsers for external design formats (pure Python standard library).

``kicad_sch`` implements multi-page KiCad schematic assembly.  It is wired
into :func:`smokecheck.kicad_parser.load_schematic`, so callers normally do
not import it directly.
"""

from .kicad_sch import SheetInfo, build_hierarchical_schematic, load_hierarchical_schematic

__all__ = [
    "SheetInfo",
    "build_hierarchical_schematic",
    "load_hierarchical_schematic",
]
