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
    font.pixelSize: 14
    focus: true
    property bool controlsVisible: true
    property real canvasX: (width-canvasWidth)/2
    property real canvasY: 42+(height-42-canvasHeight)/2
    property real canvasWidth: Math.min(width, Math.max(height-42,1)*16/9)
    property real canvasHeight: canvasWidth*9/16
    property color canvasBorder: "transparent"
    function showControls() { controlsVisible = true; idle.restart() }
    function clockText(ms) {
        let cs = Math.floor(ms / 10)
        return Math.floor(cs / 6000).toString().padStart(2, "0") + ":"
            + (Math.floor(cs / 100) % 60).toString().padStart(2, "0") + "." + (cs % 100).toString().padStart(2, "0")
    }
    component WindowButton: ToolButton {
        implicitWidth: 28
        implicitHeight: 28
        padding: 0
        font.family: "Microsoft YaHei UI"
        font.pointSize: 13
        contentItem: Text { text: parent.text; font: parent.font; color: "white"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
        background: Rectangle { radius: 4; color: parent.down ? "#48ffffff" : parent.hovered ? "#30ffffff" : "transparent" }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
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
        onClicked: { if (playerControls.experimental) singleTap.restart(); else playerControls.toggle() }
        onDoubleClicked: { singleTap.stop(); playerControls.fullscreen(); root.showControls() }
    }
    Timer { id: singleTap; interval: 220; onTriggered: playerControls.toggle() }
    Timer {
        id: idle
        interval: 2600
        onTriggered: {
            if (topHover.hovered || bottomHover.hovered) restart()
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
            Label { text: playerControls.title; color: "#F8FAFC"; font.family: "Microsoft YaHei UI"; font.pointSize: 9.5; elide: Text.ElideRight; Layout.fillWidth: true; Layout.minimumWidth: 0 }
            WindowButton {
                text: playerControls.backendText
                visible: !playerControls.experimental
                implicitWidth: playerControls.backendWidth
                font.pointSize: 9
                onClicked: playerControls.backendAction()
                contentItem: Text { text: parent.text; font: parent.font; color: "#d2ffffff"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                background: Rectangle { color: parent.down ? "#1cffffff" : parent.hovered ? "#12ffffff" : "transparent"; radius: 4; border.color: "#24ffffff" }
            }
            Label { text: "滤镜"; color: "#dddddd"; visible: playerControls.experimental && root.width > 760 }
            ComboBox {
                objectName: "filterControl"
                visible: playerControls.experimental
                model: ["无滤镜", "棱镜色散", "水波微震", "CRT 故障", "高光柔焦"]
                currentIndex: playerControls.filterIndex
                implicitWidth: 112
                onActivated: function(index) { playerControls.setFilter(index) }
            }
            Label {
                text: "预览质量"; color: "#a0ffffff"; font.family: "Microsoft YaHei UI"; font.pointSize: 9
                Layout.preferredWidth: 48; horizontalAlignment: Text.AlignRight
                visible: !playerControls.experimental && root.width >= 560
            }
            ComboBox {
                id: qualityCombo
                objectName: "qualityControl"
                model: ["流畅（1/4）", "均衡（1/2）", "清晰（1/1）"]
                currentIndex: playerControls.quality
                implicitWidth: 120
                implicitHeight: 28
                font.family: "Microsoft YaHei UI"
                font.pointSize: 9
                leftPadding: 6; rightPadding: 22
                contentItem: Text { text: qualityCombo.displayText; font: qualityCombo.font; color: "#d2ffffff"; verticalAlignment: Text.AlignVCenter }
                indicator: Item { }
                ToolTip.visible: hovered
                ToolTip.text: playerControls.qualityTooltip
                background: Rectangle { radius: 4; color: qualityCombo.down ? "#1cffffff" : qualityCombo.hovered ? "#12ffffff" : "transparent"; border.color: "#24ffffff" }
                onActivated: function(index) { playerControls.setQuality(index) }
            }
            WindowButton { objectName: "minimizeButton"; text: "－"; onClicked: playerControls.minimize() }
            WindowButton { objectName: "fullscreenButton"; text: "□"; onClicked: playerControls.fullscreen() }
            WindowButton { objectName: "closeButton"; text: "×"; onClicked: playerControls.close() }
        }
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
                text: playerControls.playing ? "暂停" : "播放"
                implicitWidth: 36; implicitHeight: 36
                ToolTip.text: "播放 / 暂停 (Space)"
                ToolTip.visible: hovered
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
            Label { objectName: "timecode"; text: root.clockText(playerControls.position); color: "#d2ffffff"; font.family: "Consolas"; font.pointSize: 9.5; Layout.preferredWidth: 80; horizontalAlignment: Text.AlignRight }
            Label { text: playerControls.fpsText; color: "#d2ffffff"; font.family: "Consolas"; font.pointSize: 9.5; Layout.preferredWidth: 58; horizontalAlignment: Text.AlignRight }
            Label { text: "音量"; color: "#d2ffffff"; font.family: "Consolas"; font.pointSize: 9.5; Layout.preferredWidth: 28; horizontalAlignment: Text.AlignHCenter }
            PlayerSlider {
                objectName: "volumeControl"
                Layout.preferredWidth: 64
                from: 0; to: 100; externalValue: playerControls.volume
                stepSize: 1
                ToolTip.visible: hovered
                ToolTip.text: "预览音量：" + playerControls.volume + "%"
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
