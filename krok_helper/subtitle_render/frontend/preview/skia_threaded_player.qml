import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Pane {
    id: root
    padding: 0
    background: Rectangle { color: "black" }
    palette.window: "#202225"
    palette.base: "#25272a"
    palette.button: "#303337"
    palette.buttonText: "#ffffff"
    palette.text: "#ffffff"
    palette.windowText: "#ffffff"
    palette.highlight: "#6ca9eb"
    palette.highlightedText: "#ffffff"
    font: {
        const uiFont = playerControls.uiFonts.interfaceFont
        uiFont.pixelSize = 14
        return uiFont
    }
    readonly property font timecodeFont: {
        const uiFont = playerControls.uiFonts.fixedFont
        uiFont.pointSize = 9.5
        return uiFont
    }
    focus: true
    property bool controlsVisible: true
    // SkiaThreadedCanvas.resize_surface() owns this geometry. Do not bind it to
    // the window size: QObject.setProperty() leaves a binding alive, so the next
    // resize would overwrite the project's shape.
    property real canvasX: 0
    property real canvasY: 0
    property real canvasWidth: 0
    property real canvasHeight: 0
    property color canvasBorder: "transparent"
    function showControls() { controlsVisible = true; idle.restart() }
    function clockText(ms) {
        let cs = Math.floor(ms / 10)
        return Math.floor(cs / 6000).toString().padStart(2, "0") + ":"
            + (Math.floor(cs / 100) % 60).toString().padStart(2, "0") + "." + (cs % 100).toString().padStart(2, "0")
    }
    component OverlayLabel: Label {
        color: "white"
        style: Text.Outline
        styleColor: "#b4000000"
        verticalAlignment: Text.AlignVCenter
    }
    component WindowButton: ToolButton {
        id: windowButton
        property url iconSource: ""
        property int iconSize: 14
        implicitWidth: 28
        implicitHeight: 28
        padding: 0
        font.pointSize: 13
        contentItem: Item {
            Text {
                anchors.fill: parent
                visible: windowButton.iconSource.toString().length === 0
                text: windowButton.text
                font: windowButton.font
                color: "white"
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
            }
            Image {
                anchors.centerIn: parent
                visible: windowButton.iconSource.toString().length > 0
                width: windowButton.iconSize
                height: windowButton.iconSize
                source: windowButton.iconSource
                sourceSize.width: windowButton.iconSize * 2
                sourceSize.height: windowButton.iconSize * 2
                smooth: true
            }
        }
        background: Rectangle { radius: 4; color: parent.down ? "#48ffffff" : parent.hovered ? "#30ffffff" : "transparent" }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
    }
    component MenuSurface: Rectangle {
        radius: 7
        color: root.palette.base
        border.color: "#40ffffff"
    }
    component PlayerTip: ToolTip {
        delay: 450
        visible: parent && parent.hovered && root.controlsVisible
        width: Math.min(implicitWidth, root.width - 12, 380)
        x: parent ? (parent.width - width) / 2 : 0
        padding: 8
        font: root.font
        palette.toolTipText: root.palette.text
        background: MenuSurface { }
    }
    component MenuRow: Rectangle {
        property bool selected: false
        radius: 4
        color: parent.hovered || parent.highlighted ? "#374759" : selected ? "#30353b" : "transparent"
        Rectangle {
            visible: parent.selected
            x: 3
            anchors.verticalCenter: parent.verticalCenter
            width: 3
            height: 14
            radius: 1.5
            color: root.palette.highlight
        }
    }
    component PlayerCombo: ComboBox {
        id: combo
        implicitHeight: 28
        leftPadding: 8
        rightPadding: 24
        font.pointSize: 9
        contentItem: Text {
            text: combo.displayText
            textFormat: Text.PlainText
            font: combo.font
            color: root.palette.buttonText
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        indicator: Item {
            x: combo.width - 19
            y: (combo.height - height) / 2
            width: 10
            height: 6
            Repeater {
                model: 2
                Rectangle {
                    x: index * 4
                    y: 2
                    width: 6
                    height: 1.5
                    radius: 0.75
                    color: "#d2ffffff"
                    rotation: index ? -42 : 42
                }
            }
        }
        background: Rectangle {
            radius: 5
            color: combo.down ? "#394352" : combo.hovered ? "#353b44" : "#292d34"
            border.color: "#40ffffff"
        }
    }
    component PlayerSlider: Slider {
        id: slider
        property real externalValue: 0
        signal userChanged(real nextValue)
        value: externalValue
        onMoved: userChanged(value)
        implicitHeight: 24
        leftPadding: 7
        rightPadding: 7
        background: Rectangle {
            x: 7; y: (slider.height-height)/2
            width: Math.max(slider.width-14,1); height: 3.5; radius: height/2
            color: "#69ffffff"
            Rectangle { width: slider.visualPosition*parent.width; height: parent.height; radius: height/2; color: "#5AA9FF" }
        }
        handle: Rectangle {
            x: 7+slider.visualPosition*Math.max(slider.width-14,1)-7.5
            y: (slider.height-height)/2
            width: 15; height: 15; radius: 7.5; color: "#50000000"
            Rectangle { anchors.centerIn: parent; width: 13; height: 13; radius: 6.5; color: "white"; border.color: "#5AA9FF"; border.width: 2 }
        }
        // The original PlayerProgressSlider seeks immediately on press and drag.
        MouseArea {
            anchors.fill: parent
            onPressed: function(mouse) { updateValue(mouse.x) }
            onPositionChanged: function(mouse) { if (pressed) updateValue(mouse.x) }
            onWheel: function(wheel) {
                slider.userChanged(Math.max(slider.from,Math.min(slider.to,slider.externalValue+wheel.angleDelta.y/120*slider.stepSize*3)))
                wheel.accepted = true
                root.showControls()
            }
            function updateValue(x) {
                slider.userChanged(Math.round(slider.from + Math.max(0,Math.min(1,(x-7)/Math.max(slider.width-14,1))) * (slider.to-slider.from)))
            }
        }
    }
    Keys.onSpacePressed: { playerControls.toggle(); showControls() }
    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_F5 && !playerControls.experimental) {
            if (!event.isAutoRepeat) playerControls.refreshPreview()
            event.accepted = true
        }
        if (event.key === Qt.Key_Z) { playerControls.seekRelative(-5000); event.accepted = true }
        if (event.key === Qt.Key_X) { playerControls.seekRelative(5000); event.accepted = true }
        if (event.key === Qt.Key_Escape) { playerControls.leaveFullscreen(); event.accepted = true }
        showControls()
    }

    // Match DropPanel's frame below its opaque viewport, including the way
    // the content covers the inside of the rounded border.
    Rectangle {
        visible: !playerControls.experimental
        x: sceneLoader.x-1; y: sceneLoader.y-1
        width: sceneLoader.width+2; height: sceneLoader.height+2
        color: "transparent"; border.color: root.canvasBorder; border.width: 1; radius: 8
    }
    Loader {
        id: sceneLoader
        objectName: "sceneLoader"
        x: playerControls.experimental ? (root.width-width)/2 : root.canvasX
        y: playerControls.experimental ? 42+(root.height-42-height)/2 : root.canvasY
        width: playerControls.experimental ? Math.min(root.width,Math.max(root.height-42,1)*(item ? item.outputWidth/item.outputHeight : 16/9)) : root.canvasWidth
        height: playerControls.experimental ? width/(item ? item.outputWidth/item.outputHeight : 16/9) : root.canvasHeight
        source: "skia_quick_canvas.qml"
    }
    DropArea {
        anchors.fill: parent
        onEntered: function(drag) {
            drag.accepted = drag.hasUrls && playerControls.acceptsDrop(drag.urls[0])
        }
        onDropped: function(drop) {
            if (drop.hasUrls && playerControls.acceptsDrop(drop.urls[0])) {
                playerControls.drop(drop.urls[0]); drop.acceptProposedAction()
            }
        }
    }
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        onPositionChanged: root.showControls()
        onClicked: singleTap.restart()
        onDoubleClicked: {
            // 双击的第二下不会再触发 clicked。若第一下已生效，第二下就切回原来的播放状态。
            if (singleTap.running) singleTap.stop()
            else playerControls.toggle()
            playerControls.fullscreen()
            root.showControls()
        }
    }
    Timer { id: singleTap; interval: 220; onTriggered: playerControls.toggle() }
    Timer {
        id: idle
        interval: 2600
        onTriggered: {
            if (topHover.hovered || bottomHover.hovered || timecodeMenu.visible ||
                    qualityCombo.popup.visible || filterCombo.popup.visible) restart()
            else root.controlsVisible = false
        }
    }

    Rectangle {
        id: top
        objectName: "topControls"
        width: parent.width
        height: 42
        color: "#060708"
        HoverHandler { id: topHover }
        MouseArea { anchors.fill: parent; onPressed: playerControls.startMove(); onDoubleClicked: playerControls.fullscreen() }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 8
            spacing: 8
            Label { text: playerControls.title; color: "#F8FAFC"; font.pointSize: 9.5; elide: Text.ElideRight; Layout.fillWidth: true; Layout.minimumWidth: 0 }
            WindowButton {
                text: playerControls.backendText
                visible: !playerControls.experimental && root.width >= root.qualityMinWidth + implicitWidth + 8
                implicitWidth: playerControls.backendWidth
                font.pointSize: 9
                onClicked: playerControls.backendAction()
                contentItem: Text { text: parent.text; font: parent.font; color: "#d2ffffff"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                background: Rectangle { color: parent.down ? "#1cffffff" : parent.hovered ? "#12ffffff" : "transparent"; radius: 4; border.color: "#24ffffff" }
            }
            Label { text: playerControls.captions.filter; color: "#dddddd"; visible: playerControls.experimental && root.width > 760 }
            PlayerCombo {
                id: filterCombo
                objectName: "filterControl"
                visible: playerControls.experimental
                model: playerControls.filterModel
                textRole: "display"
                currentIndex: playerControls.filterIndex
                implicitWidth: 112
                onActivated: function(index) { playerControls.setFilter(index) }
                popup: Popup {
                    id: filterPopup
                    property int categoryIndex: 0
                    readonly property var category: playerControls.filterCategories[categoryIndex]
                    // 切页只改变浏览位置，点击选项或按回车时再写入样式。
                    function browse(index) {
                        categoryIndex = index
                        const row = filterCombo.currentIndex - category.first
                        filterList.currentIndex = row >= 0 && row < category.count ? row : 0
                        filterList.forceLayout()
                        filterList.positionViewAtIndex(filterList.currentIndex, ListView.Contain)
                        filterList.forceActiveFocus()
                    }
                    function choose(row) {
                        if (row < 0 || row >= category.count) return
                        filterCombo.activated(category.first + row)
                        close()
                    }
                    y: filterCombo.height
                    width: Math.min(root.width - 12, Math.max(filterCombo.width, 296))
                    height: Math.min(categoryBar.height + 6 + filterList.contentHeight + topPadding + bottomPadding,
                                     Math.max(0, root.height - top.height - 12))
                    margins: 6
                    padding: 4
                    focus: true
                    palette: root.palette
                    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                    onOpened: browse(0)
                    onClosed: categoryIndex = 0
                    background: MenuSurface { }
                    contentItem: Item {
                        // 分类栏在滚动区外，列表滚到末尾后仍可直接切换。
                        RowLayout {
                            id: categoryBar
                            objectName: "filterCategoryBar"
                            anchors.top: parent.top
                            anchors.left: parent.left
                            anchors.right: parent.right
                            height: 30
                            spacing: 4
                            Repeater {
                                model: playerControls.filterCategories
                                delegate: Button {
                                    id: categoryButton
                                    objectName: "filterCategoryTab"
                                    required property int index
                                    required property var modelData
                                    readonly property bool active: index === filterPopup.categoryIndex
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: 1
                                    Layout.fillHeight: true
                                    padding: 0
                                    text: modelData.label
                                    Accessible.name: modelData.title
                                    PlayerTip { text: modelData.title }
                                    onClicked: filterPopup.browse(index)
                                    contentItem: Label {
                                        text: categoryButton.text
                                        font.weight: categoryButton.active ? Font.DemiBold : Font.Normal
                                        horizontalAlignment: Text.AlignHCenter
                                        verticalAlignment: Text.AlignVCenter
                                        color: categoryButton.active ? "#101a26" : "#ecf1f7"
                                    }
                                    background: Rectangle {
                                        radius: 5
                                        color: categoryButton.active ? root.palette.highlight
                                             : categoryButton.hovered ? "#374759" : "#30353b"
                                    }
                                }
                            }
                        }
                        ListView {
                            id: filterList
                            anchors.top: categoryBar.bottom
                            anchors.topMargin: 6
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            clip: true
                            model: filterPopup.categoryIndex === 0 ? filterCombo.model : filterPopup.category.count
                            highlightMoveDuration: 0
                            keyNavigationEnabled: true
                            Keys.onPressed: function(event) {
                                if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                                    currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
                                    event.accepted = true
                                }
                            }
                            Keys.onReturnPressed: filterPopup.choose(currentIndex)
                            Keys.onEnterPressed: filterPopup.choose(currentIndex)
                            Keys.onSpacePressed: filterPopup.choose(currentIndex)
                            ScrollBar.vertical: ScrollBar { }
                            delegate: ItemDelegate {
                                id: filterOption
                                objectName: "filterOption"
                                required property int index
                                readonly property int sourceIndex: filterPopup.category.first + index
                                width: filterList.width
                                height: 28
                                leftPadding: 20
                                text: playerControls.filterLabels[sourceIndex] || ""
                                highlighted: filterList.currentIndex === index
                                hoverEnabled: true
                                onClicked: filterPopup.choose(index)
                                contentItem: Text {
                                    text: filterOption.text
                                    font: filterOption.font
                                    color: "#f5f7fa"
                                    elide: Text.ElideRight
                                    verticalAlignment: Text.AlignVCenter
                                }
                                background: MenuRow { selected: filterOption.sourceIndex === filterCombo.currentIndex }
                            }
                            // 分类页仅有选项，整数模型不创建任何分组标题委托。
                            section.property: "groupTitle"
                            section.delegate: filterPopup.categoryIndex === 0 ? groupHeaderComponent : null
                            Component {
                                id: groupHeaderComponent
                                Item {
                                    id: groupHeader
                                    required property string section
                                    width: filterList.width
                                    height: section.length > 0 ? 24 : 0
                                    clip: true
                                    Rectangle {
                                        x: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 5
                                        height: 5
                                        radius: 2.5
                                        color: root.palette.highlight
                                    }
                                    Label {
                                        id: groupLabel
                                        objectName: groupHeader.height > 0 ? "filterGroupHeading" : ""
                                        x: 20
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: groupHeader.section
                                        font: {
                                            const headerFont = playerControls.uiFonts.interfaceFont
                                            headerFont.pointSize = 8
                                            headerFont.weight = Font.DemiBold
                                            return headerFont
                                        }
                                        color: "#b3ffffff"
                                    }
                                    Rectangle {
                                        anchors.left: groupLabel.right
                                        anchors.leftMargin: 8
                                        anchors.right: parent.right
                                        anchors.rightMargin: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        height: 1
                                        color: "#30ffffff"
                                    }
                                }
                            }
                        }
                    }
                }
            }
            CheckBox {
                id: liveControl
                objectName: "livePreviewControl"
                visible: !playerControls.experimental
                checked: playerControls.experimental || playerControls.livePreview
                text: playerControls.captions.live
                font.pointSize: 9
                padding: 0
                spacing: 5
                indicator: Rectangle {
                    implicitWidth: 15; implicitHeight: 15
                    y: (parent.height - height) / 2
                    radius: 3
                    color: liveControl.checked ? "#5AA9FF" : "transparent"
                    border.color: liveControl.checked ? "#5AA9FF" : "#a0ffffff"
                    Text { anchors.centerIn: parent; text: "✓"; visible: liveControl.checked; color: "#101820"; font.bold: true }
                }
                contentItem: Text {
                    text: liveControl.text; font: liveControl.font; color: "#F8FAFC"
                    leftPadding: liveControl.indicator.width + liveControl.spacing
                    verticalAlignment: Text.AlignVCenter
                }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                PlayerTip { text: playerControls.captions.liveHint }
                onClicked: playerControls.toggleLivePreview()
            }
            WindowButton {
                objectName: "refreshPreviewControl"
                visible: !playerControls.experimental && !playerControls.livePreview
                text: "↻"
                Accessible.name: playerControls.captions.refresh
                PlayerTip { text: playerControls.captions.refresh }
                onClicked: playerControls.refreshPreview()
            }
            Label {
                text: playerControls.captions.quality; color: "#a0ffffff"; font.pointSize: 9
                horizontalAlignment: Text.AlignRight
                visible: !playerControls.experimental && root.width >= root.qualityMinWidth + playerControls.backendWidth + implicitWidth + 16
            }
            PlayerCombo {
                id: qualityCombo
                objectName: "qualityControl"
                visible: playerControls.experimental || root.width >= root.qualityMinWidth
                model: playerControls.captions.qualities
                currentIndex: playerControls.quality
                implicitWidth: 120
                PlayerTip {
                    text: playerControls.qualityTooltip
                    visible: qualityCombo.hovered && !qualityCombo.popup.visible && root.controlsVisible
                }
                delegate: ItemDelegate {
                    required property int index
                    required property string modelData
                    objectName: "qualityOption_" + index
                    width: qualityCombo.popup.availableWidth
                    height: 32
                    leftPadding: 14
                    text: modelData
                    highlighted: qualityCombo.highlightedIndex === index
                    hoverEnabled: true
                    background: MenuRow { selected: parent.index === qualityCombo.currentIndex }
                }
                popup: Popup {
                    y: qualityCombo.height + 4
                    width: qualityCombo.width
                    padding: 4
                    palette: root.palette
                    background: MenuSurface { }
                    contentItem: ListView {
                        implicitHeight: contentHeight
                        model: qualityCombo.delegateModel
                        currentIndex: qualityCombo.highlightedIndex
                        highlightMoveDuration: 0
                    }
                }
                onActivated: function(index) { playerControls.setQuality(index) }
            }
            WindowButton {
                objectName: "minimizeButton"
                iconSource: playerControls.minimizeIcon
                Accessible.name: playerControls.captions.minimize
                PlayerTip { text: playerControls.captions.minimize }
                onClicked: playerControls.minimize()
            }
            WindowButton {
                objectName: "fullscreenButton"
                iconSource: playerControls.maximizeIcon
                Accessible.name: playerControls.expanded ? playerControls.captions.restore : playerControls.captions.maximize
                PlayerTip { text: playerControls.expanded ? playerControls.captions.restore : playerControls.captions.maximize }
                onClicked: playerControls.fullscreen()
            }
            WindowButton {
                objectName: "closeButton"
                iconSource: playerControls.closeIcon
                Accessible.name: playerControls.captions.close
                PlayerTip { text: playerControls.captions.close }
                onClicked: playerControls.close()
            }
        }
    }

    // Margins, window buttons, quality combo and spacing, plus the translated
    // checkbox and (in manual mode) the refresh button.
    readonly property real qualityMinWidth: 20 + 3*28 + 120 + 5*8 + liveControl.implicitWidth
        + (playerControls.experimental || playerControls.livePreview ? 0 : 36)

    Button {
        id: pendingButton
        objectName: "pendingPreviewControl"
        x: 12; y: top.height + 10
        visible: !playerControls.experimental && playerControls.previewPending
        text: playerControls.captions.pending
        font.pointSize: 9
        horizontalPadding: 10; verticalPadding: 4
        contentItem: Text { text: pendingButton.text; font: pendingButton.font; color: "#F8FAFC" }
        background: Rectangle { color: pendingButton.hovered ? "#354961" : "#242B34"; radius: 5; border.color: "#66788F" }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        PlayerTip { text: playerControls.captions.refresh }
        onClicked: playerControls.refreshPreview()
    }

    Rectangle {
        id: bottom
        objectName: "bottomControls"
        width: parent.width
        height: 58
        anchors.bottom: parent.bottom
        visible: root.controlsVisible
        color: "transparent"
        HoverHandler { id: bottomHover }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12; anchors.rightMargin: 12
            anchors.topMargin: 6; anchors.bottomMargin: 6
            spacing: 10
            ToolButton {
                objectName: "playButton"
                text: playerControls.playing ? playerControls.captions.pause : playerControls.captions.play
                implicitWidth: 36; implicitHeight: 36
                PlayerTip { text: playerControls.captions.playHint }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                contentItem: Item { Image { anchors.centerIn: parent; width: 24; height: 24; source: playerControls.playIcon } }
                background: Rectangle { radius: 18; color: parent.down ? "#42ffffff" : parent.hovered ? "#2affffff" : "transparent" }
                onClicked: { playerControls.toggle(); root.forceActiveFocus(); root.showControls() }
            }
            PlayerSlider {
                objectName: "seekControl"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                from: 0; to: playerControls.duration; externalValue: playerControls.position
                stepSize: 50
                onUserChanged: function(value) { playerControls.seek(Math.round(value)); root.showControls() }
            }
            OverlayLabel {
                id: timecodeLabel
                objectName: "timecode"
                // 单击复制当前时间，右键选格式；复制后短暂显示「已复制」。
                property bool copied: false
                function copyTime(format, ms) {
                    playerControls.copyTime(format, ms)
                    copied = true
                    copiedFlash.restart()
                }
                text: copied ? playerControls.captions.copied : root.clockText(playerControls.position)
                font: root.timecodeFont
                Layout.preferredWidth: Math.max(80, implicitWidth)
                horizontalAlignment: Text.AlignRight
                rightPadding: 1
                PlayerTip {
                    text: playerControls.captions.copyHint
                    visible: timecodeArea.containsMouse && !timecodeMenu.visible && root.controlsVisible
                }
                Timer { id: copiedFlash; interval: 800; onTriggered: timecodeLabel.copied = false }
                MouseArea {
                    id: timecodeArea
                    objectName: "timecodeCopyArea"
                    anchors.fill: parent
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    cursorShape: Qt.PointingHandCursor
                    onClicked: function(mouse) {
                        if (mouse.button === Qt.RightButton) {
                            timecodeMenu.choices = playerControls.timeCopyChoices(playerControls.position)
                            timecodeMenu.contentItem.forceLayout()
                            timecodeMenu.popup(timecodeArea, mouse.x, -timecodeMenu.height - 6)
                        } else {
                            timecodeLabel.copyTime("display", playerControls.position)
                        }
                        root.showControls()
                    }
                }
                Menu {
                    id: timecodeMenu
                    objectName: "timecodeMenu"
                    property var choices: []
                    margins: 6
                    padding: 5
                    palette: root.palette
                    background: MenuSurface { implicitWidth: 234 }
                    // Keep all four formats clickable as soon as the menu opens.
                    contentItem: Column {
                        Repeater { model: timecodeMenu.contentModel }
                    }
                    // Keep the same delegates when the next right-click updates the timestamp.
                    Instantiator {
                        model: timecodeMenu.choices.length
                        delegate: MenuItem {
                            required property int index
                            readonly property var choice: timecodeMenu.choices[index]
                            objectName: "timecodeCopy_" + choice.format
                            text: choice.text
                            implicitHeight: 32
                            leftPadding: 12
                            hoverEnabled: true
                            background: MenuRow { }
                            onTriggered: timecodeLabel.copyTime(choice.format, choice.ms)
                        }
                        onObjectAdded: function(index, object) { timecodeMenu.insertItem(index, object) }
                        onObjectRemoved: function(index, object) { timecodeMenu.removeItem(object) }
                    }
                }
            }
            OverlayLabel {
                objectName: "fpsLabel"
                text: playerControls.fpsText; font: root.timecodeFont
                Layout.preferredWidth: 58; horizontalAlignment: Text.AlignRight
            }
            OverlayLabel {
                objectName: "volumeLabel"
                text: playerControls.captions.volume; font.pointSize: 9.5
                Layout.preferredWidth: Math.max(28, implicitWidth); horizontalAlignment: Text.AlignHCenter
            }
            PlayerSlider {
                objectName: "volumeControl"
                Layout.preferredWidth: 64
                from: 0; to: 100; externalValue: playerControls.volume
                stepSize: 1
                PlayerTip { text: playerControls.captions.volumeHint.arg(playerControls.volume) }
                onUserChanged: function(value) { playerControls.setVolume(Math.round(value)); root.showControls() }
            }
        }
    }

    Rectangle {
        anchors.right: parent.right
        anchors.top: top.bottom
        anchors.margins: 10
        width: statusLabel.implicitWidth + 20
        height: 30
        color: "#d20e1016"
        radius: height/2
        visible: playerControls.loading || playerControls.status !== "Skia GPU"
        Text { id: statusLabel; anchors.centerIn: parent; color: "white"; text: playerControls.status }
    }

    Repeater {
        model: [1, 2, 4, 8, 3, 6, 9, 12]
        delegate: MouseArea {
            enabled: !playerControls.expanded
            required property int modelData
            readonly property bool leftEdge: (modelData & 1) !== 0
            readonly property bool topEdge: (modelData & 2) !== 0
            readonly property bool rightEdge: (modelData & 4) !== 0
            readonly property bool bottomEdge: (modelData & 8) !== 0
            readonly property bool corner: (leftEdge || rightEdge) && (topEdge || bottomEdge)
            x: rightEdge ? root.width-width : leftEdge ? 0 : 14
            y: bottomEdge ? root.height-height : topEdge ? 0 : 14
            width: (leftEdge || rightEdge) ? (corner ? 14 : 6) : root.width-28
            height: (topEdge || bottomEdge) ? (corner ? 14 : 6) : root.height-28
            cursorShape: corner ? (leftEdge === topEdge ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor)
                                : (leftEdge || rightEdge ? Qt.SizeHorCursor : Qt.SizeVerCursor)
            onPressed: playerControls.beginResize(modelData)
            onPositionChanged: if (pressed) playerControls.resizeToCursor()
            onReleased: playerControls.endResize()
        }
    }
}
