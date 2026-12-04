"""Backend-neutral effect semantics shared by every subtitle renderer.

Particle planning, glow/shadow metrics, gradient stops and scanline colour
rules live here so the Skia scene IR does not depend on the legacy Painter
modules under ``engine.render``. Nothing in this package may import
``engine.painter`` or ``engine.render.{elements,effects,core,adapters}``.
"""
