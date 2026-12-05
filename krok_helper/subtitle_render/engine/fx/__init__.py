"""Backend-neutral effect semantics shared by every subtitle renderer.

Particle planning, glow/shadow metrics, gradient stops and scanline colour
rules live here, free of Qt painting, so the Skia scene IR and the property
thumbnails share one definition.
"""
