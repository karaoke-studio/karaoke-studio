from __future__ import annotations

from typing import get_args

import numpy as np
import pytest
from PyQt6.QtGui import QImage

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import (
    EntryAnimation,
    ExitAnimation,
)
from krok_helper.subtitle_render.settings.property_controllers import PropertyStyleController


def pixels(image):
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    return np.frombuffer(bytes(bits), np.uint8).reshape(image.height(), image.width(), 4)


@pytest.mark.parametrize("field, kinds", [
    ("entry_anim", EntryAnimation), ("exit_anim", ExitAnimation),
    ("section_head_anim", EntryAnimation), ("section_tail_anim", ExitAnimation),
])
def test_property_style_controller_accepts_every_registered_animation(field, kinds):
    controller = PropertyStyleController()
    for value in get_args(kinds):
        result = controller.update(Style(), {field: value}, force_global=True)
        assert getattr(result.style, field) == value


