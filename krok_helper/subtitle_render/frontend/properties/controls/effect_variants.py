"""同类动画共用一个主菜单项，具体图案、方向或样式仍然选取原效果 ID。"""
from collections.abc import Callable, Iterable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer
from PyQt6.QtWidgets import QWidget

from krok_helper.subtitle_render.domain.effect_catalog import EffectFamily, effect_family
from .effect_fields import EffectField
from .inputs import WheelFocusedComboBox
from .layout import compact_property_control
from .skia_thumbnail_service import SkiaThumbnailSlot
from ..text import add_choice, bind, t


class EffectFamilyPreview(QObject):
    """主菜单悬停时按目录轮播各个样片，选择值只由菜单点击负责。"""

    def __init__(self, menu: QWidget) -> None:
        super().__init__(menu)
        self._timer = QTimer(self)
        self._timer.setObjectName("EffectFamilyPreviewTimer")
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._row = -1
        self._family: EffectFamily | None = None
        self._index = 0
        self._play: Callable[[str, str], int] | None = None
        self._slot: SkiaThumbnailSlot | None = None

    def show(self, row: int, scope: str, key: str, play: Callable[[str, str], int],
             *, slot: SkiaThumbnailSlot | None = None) -> None:
        """从菜单代表的具体样式起播；重复收到同一行的悬停事件时继续当前进度。"""
        if row == self._row:
            return
        self.stop()
        family = effect_family(scope, key) if scope else None
        if family is None:
            play(key, "")
            return
        self._row = row
        self._family = family
        self._play = play
        self._slot = slot
        if slot is not None:
            slot.settled.connect(self._start_cycle)
        self._index = next(i for i, (member, _) in enumerate(family.variants) if member == key)
        self._play_current()

    def _play_current(self) -> None:
        """标题与画布使用同一项，各样式按自己的样片时长切换。"""
        family = self._family
        if family is None or self._play is None:
            return
        key, label = family.variants[self._index]
        title = f"{t(family.title)} · {t(label)}  {self._index + 1}/{len(family.variants)}"
        duration = self._play(key, title)
        if self._family is family:
            self._timer.setInterval(duration)
            if self._slot is None or not self._slot.loading:
                self._start_cycle()

    def _start_cycle(self) -> None:
        """样片就绪才开始计时，渲染失败时也允许轮播继续。"""
        self._timer.start()

    def _advance(self) -> None:
        """最后一项播完后回到目录首项。"""
        self._timer.stop()
        if self._family is not None:
            self._index = (self._index + 1) % len(self._family.variants)
            self._play_current()

    def stop(self) -> None:
        """离开当前行时取消下一轮，并释放指向弹窗的回调。"""
        self._timer.stop()
        if self._slot is not None and not sip.isdeleted(self._slot):
            self._slot.settled.disconnect(self._start_cycle)
        self._slot = None
        self._row = -1
        self._family = None
        self._play = None


class EffectChoiceComboBox(WheelFocusedComboBox):
    """对外保留扁平 ID 和索引，显示菜单时将同族成员缩成一项。"""

    variant_field: "EffectVariantField | None" = None
    _is_variant_picker = False

    def popup_choices(self, indices: Iterable[int]) -> list[tuple[int, str]]:
        """以历史索引响应菜单动作；重选当前项时沿用其确切的旧 ID。"""
        if self.variant_field is None:
            return [(i, self.itemText(i)) for i in indices]

        scope = self.variant_field.scope
        current = self.currentIndex()
        selected_family = effect_family(scope, self.currentData())
        seen = set()
        result = []
        for i in indices:
            family = effect_family(scope, self.itemData(i))
            if family is None:
                result.append((i, self.itemText(i)))
            elif family not in seen:
                seen.add(family)
                # 当前样式决定高亮、点击和样片起点；首次选中时使用目录首项。
                chosen = current if family == selected_family else self.findData(family.variants[0][0])
                result.append((chosen if chosen >= 0 else i, t(family.title)))
        return result

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - Qt API
        """程序化回填常会屏蔽模型信号，参数显示仍须立即跟随。"""
        super().setCurrentIndex(index)
        if self.variant_field is not None:
            self.variant_field.sync()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Tab 聚焦后可用方向键切换动画或其样式，触发与鼠标一致的值变更。"""
        key = event.key()
        if ((self.variant_field is not None or self._is_variant_picker)
                and key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End)):
            choices = [i for i, _ in self.popup_choices(range(self.count())) if self.items[i].isEnabled]
            if choices:
                row = choices.index(self.currentIndex()) if self.currentIndex() in choices else -1
                if key == Qt.Key.Key_Home:
                    row = 0
                elif key == Qt.Key.Key_End:
                    row = len(choices) - 1
                else:
                    row += 1 if key == Qt.Key.Key_Down else -1
                self._onItemClicked(choices[max(0, min(row, len(choices) - 1))])
            event.accept()
            return
        super().keyPressEvent(event)


class EffectVariantField(EffectField):
    """放在主动画旁边的参数选择器，仅对含多个旧效果的动画可见。"""

    def __init__(self, main: EffectChoiceComboBox, scope: str) -> None:
        self.combo = main.make_variant_combo(main.parentWidget())
        self.combo._is_variant_picker = True
        compact_property_control(self.combo)
        self.main = main
        self.scope = scope
        self._family: EffectFamily | None = None
        super().__init__("", self.combo, parent=main.parentWidget())
        self.label.setBuddy(self.combo)
        self.combo.currentIndexChanged.connect(self._choose_variant)
        main.variant_field = self
        main.installEventFilter(self)
        self.sync()

    def _follow_controls(self) -> None:
        """显示与否只看当前动画有没有具体样式，见 ``sync``。"""

    def has_choices(self) -> bool:
        """当前动画是否有好几种具体样式可选。"""
        return self._family is not None

    def sync(self) -> None:
        """读取父项而不发出写回信号，防止加载旧项目时被首个样式覆盖。"""
        key = self.main.currentData()
        family = effect_family(self.scope, key)
        if family is not None:
            with QSignalBlocker(self.combo):
                if self._family != family:
                    self.combo.clear()
                    for variant, label in family.variants:
                        add_choice(self.combo, label, variant)
                    bind(self.label.setText, family.parameter)
                    bind(self.combo.setAccessibleName, "{effect}的{parameter}", effect=t(family.title), parameter=t(family.parameter))
                self.combo.setCurrentIndex(self.combo.findData(key))
        self._family = family
        self.setVisible(family is not None)
        self.setEnabled(self.main.isEnabled())

    def _choose_variant(self, index: int) -> None:
        """用户切换变体时仅更新父控件，模型继续沿原来的 ID 绑定写入。"""
        if index >= 0:
            old_index = self.main.findData(self.combo.itemData(index))
            if old_index >= 0:
                self.main.setCurrentIndex(old_index)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        """段首尾或扫字线关闭时，参数框与主控件保持相同的启用状态。"""
        if watched is self.main and event.type() == QEvent.Type.EnabledChange:
            self.setEnabled(self.main.isEnabled())
        return super().eventFilter(watched, event)


def make_variant_field(combo: EffectChoiceComboBox, scope: str) -> EffectVariantField:
    """全局、段首尾和逐行面板共用一个不增加工程字段的参数控件。"""
    return EffectVariantField(combo, scope)
