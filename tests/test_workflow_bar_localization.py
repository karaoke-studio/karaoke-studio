"""Workflow navigation keeps live state and stays within its width after translation."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest

from krok_helper import workflow_bar
from krok_helper.workflow import WORKFLOW_LYRICS_TIMING
from krok_helper.workflow_bar import WORKFLOW_STEPS, WorkflowStepper


def test_retranslate_keeps_current_step_and_status(qapp, monkeypatch):
    labels = {}
    monkeypatch.setattr(workflow_bar, "tr", lambda ctx, source: labels.get(source, source))
    bar = WorkflowStepper(WORKFLOW_STEPS)
    bar.setCurrentModule(WORKFLOW_LYRICS_TIMING)
    bar.setCompact(True)
    # About 170 px per step, as six steps had at 1024 px.
    bar.resize(1200, 32)
    bar.show()
    status = "Recording_" * 20 + ".sug · Unsaved"
    bar.setStepStatus(WORKFLOW_LYRICS_TIMING, status, dirty=True)
    item = bar._items[bar.currentIndex()]
    labels.update({"歌词打轴": "Timing", "逐字 / 逐句打轴": "Time words and lines"})
    changes = []
    bar.currentChanged.connect(changes.append)

    bar.retranslate_ui()
    bar.retranslate_ui()
    qapp.processEvents()
    assert bar._items[bar.currentIndex()] is item
    assert bar.isCompact()
    assert not changes
    assert item.accessibleName() == "Timing"
    assert item.accessibleDescription() == status
    assert status in item.toolTip()
    assert item.title_label.text().startswith("* Timing")
    assert status not in item.title_label.text()
    # At ample width the literal state is restored without a second dirty mark.
    bar.resize(3100, 32)
    bar.setStepStatus(WORKFLOW_LYRICS_TIMING, "a.sug · Unsaved", dirty=True)
    qapp.processEvents()
    assert item.title_label.text() == "Timing · a.sug · Unsaved"

    bar.setStepStatus(WORKFLOW_LYRICS_TIMING, None)
    bar.setCompact(False)
    qapp.processEvents()
    assert item.title_label.text() == "Timing"
    assert item.accessibleDescription() == "Time words and lines"


def test_long_labels_fit_and_all_steps_remain_clickable(qapp, monkeypatch):
    # Exercise expansion beyond any production language, including at the
    # reduced stepper width available on small screens beside the two tools.
    monkeypatch.setattr(workflow_bar, "tr", lambda ctx, source: source + " multilingual" * 6)
    bar = WorkflowStepper(WORKFLOW_STEPS)
    bar.resize(830, 60)
    bar.show()
    clicked = []
    bar.stepClicked.connect(clicked.append)

    for compact in (False, True, False):
        bar.setCompact(compact)
        qapp.processEvents()
        assert bar.width() == 830
        assert bar.minimumSizeHint().width() <= 830
        assert bar.rect().contains(bar._items[-1].geometry())
        for item in bar._items:
            assert item.title_label.font().weight() == QFont.Weight.Bold
            for label in (item.number_label, item.title_label, item.desc_label):
                if label.isVisible():
                    # A separately hovered child can open a second tooltip.
                    point = label.mapTo(bar, label.rect().center())
                    assert bar.childAt(point) is item
            for label in (item.title_label, item.desc_label):
                if label.isVisible():
                    text_width = label.fontMetrics().horizontalAdvance(label.text())
                    assert text_width <= label.contentsRect().width()
            assert item.title_label.text().endswith("…")
            assert item.accessibleName() in item.toolTip()
            QTest.mouseClick(item, Qt.MouseButton.LeftButton)
    assert clicked == list(range(len(WORKFLOW_STEPS))) * 3


def test_hidden_step_drops_out_with_its_separator(qapp):
    from krok_helper.workflow import WORKFLOW_BILIBILI_PUBLISH, WORKFLOW_HIRES_MIX

    bar = WorkflowStepper(WORKFLOW_STEPS)
    bar.resize(1400, 60)
    bar.show()
    publish = next(i for i, s in enumerate(WORKFLOW_STEPS) if s.module_id == WORKFLOW_BILIBILI_PUBLISH)
    middle = next(i for i, s in enumerate(WORKFLOW_STEPS) if s.module_id == WORKFLOW_HIRES_MIX)
    width_before = bar._items[0].width()

    bar.setStepVisible(WORKFLOW_BILIBILI_PUBLISH, False)
    qapp.processEvents()
    assert not bar.isStepVisible(WORKFLOW_BILIBILI_PUBLISH)
    assert bar._items[publish].isHidden()
    # No dangling "›" after the last remaining step; the others share the width.
    assert [sep.isHidden() for sep in bar._separators] == [False] * (len(bar._separators) - 1) + [True]
    assert bar._items[0].width() > width_before

    bar.setStepVisible(WORKFLOW_BILIBILI_PUBLISH, True)
    qapp.processEvents()
    assert bar.isStepVisible(WORKFLOW_BILIBILI_PUBLISH)
    assert not any(sep.isHidden() for sep in bar._separators)
    assert bar._items[0].width() == width_before

    # Hiding a step in the middle keeps exactly one separator between its neighbours.
    bar.setStepVisible(WORKFLOW_HIRES_MIX, False)
    assert bar._separators[middle].isHidden() and not bar._separators[middle - 1].isHidden()
