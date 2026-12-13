"""Value-only font decisions for an isolated layout job. Never transfer Qt objects."""
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class PreparedFonts:
    generation: int
    faces: dict
    errors: dict
    aliases: dict
    missing: dict
    canonical: dict
    fallback_names: dict
    fallback_faces: dict
    qt_names: dict


# Set only in the spawned worker, for the duration of one request.
current_fonts: ContextVar[PreparedFonts | None] = ContextVar('current_fonts', default=None)
