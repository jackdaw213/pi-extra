// The Dynamic Island: one surface at the top centre whose shape follows
// what it shows. scene.py decides the state and the size (shapeW, shapeH, animated there, so the
// input region and the blur region match every frame); this file only draws it.
//
// Shapes: a line (36 px, the current action), the line on hover (the last steps and the play/pause
// and stop buttons), the answer (the close mark, the text, scrolled inside when it is longer than the
// cap), the idle line (dim, the last result's title) and the red error line. No thinking text.
// The line has a counter at its right ("Step 3 · 12 s", dim; the label is cut before it) and, under
// the headline, the model's last remark (one dim line, 24 px: the line grows by it). Both are text
// that scene.py makes; this file only places it.
// While a follow-up take listens, the answer has a small line under its text: a pulsing dot and the words.
//
// The top corners: with no panel above the island, the body starts 16 px above the window (the screen
// edge clips it), so its top corners are off screen and square. Below the top panel (flushTop), there
// is no bleed: the body starts at the window's top edge, and its top corners are rounded.
// Clicks: only the island's rectangle (the window mask, set by overlay.py). Hover goes to
// overlay.islandHover (the island shows its last steps). A click outside the buttons goes to overlay.islandClick
// (the ask field opens under the island). Nothing here takes the keyboard.
import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py. The window's top-left, relative to its output, and its size.
    property var outputScreen: null
    property int marginTop: 0
    property int marginLeft: 0
    property int winWidth: 932
    property int winHeight: 540

    // Updated every frame.
    property real presence: 0
    property real shapeW: 640
    property real shapeH: 36
    property real targetW: 640
    property string mode: "line"
    property bool expanded: false
    property string headline: ""
    property string dot: "accent"
    property bool bold: true
    property var rows: []
    property int stepSerial: 0
    // The line's counter and the remark under the headline (scene.py sets them; "" = none).
    property string counter: ""
    property string remark: ""
    property string answer: ""
    property bool closable: false
    property bool paused: false
    property bool running: false
    property bool blurred: false
    // A follow-up take listens under the answer (scene.py sets it): the small line at the bottom.
    property bool followup: false
    property color tint: "#c08af0"
    // Set by overlay.py: the island sits below a panel (its top offset is above 0), so there is no bleed.
    property bool flushTop: false

    readonly property int bleed: flushTop ? 0 : 16
    readonly property int headerHeight: 36
    readonly property int remarkHeight: 24
    // The space at the right of the header: the close mark, the two buttons, or the edge.
    readonly property int rightReserve: win.closable ? 44 : (win.expanded && win.running ? 84 : 16)
    readonly property int textPad: 20
    readonly property int footHeight: win.followup ? 24 : 0
    readonly property color amber: "#f2c14e"
    readonly property color red: "#e5534b"

    width: winWidth
    height: winHeight
    visible: false
    color: "transparent"
    flags: Qt.FramelessWindowHint

    LayerShell.Window.screen: outputScreen
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorLeft
    LayerShell.Window.margins.top: marginTop
    LayerShell.Window.margins.left: marginLeft
    // A layer-shell margin is double-buffered: KWin applies it on the next surface commit, and Qt commits
    // only when it renders. A margin change alone renders nothing, so ask for a frame.
    onMarginTopChanged: win.update()
    onMarginLeftChanged: win.update()
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "kde-agent-island"

    function dotColor() {
        if (win.dot === "red") return win.red;
        if (win.dot === "amber") return win.amber;
        if (win.dot === "idle") return Qt.rgba(1, 1, 1, 0.45);
        return win.tint;
    }

    onStepSerialChanged: slideAnim.restart()

    // The list slides up by one row when a step comes (200 ms, ease-out).
    NumberAnimation {
        id: slideAnim
        target: listBox
        property: "slide"
        from: 24
        to: 0
        duration: 200
        easing.type: Easing.OutCubic
    }

    Item {
        id: body
        objectName: "islandBody"
        x: (win.width - win.shapeW) / 2
        y: -win.bleed
        width: win.shapeW
        height: win.shapeH + win.bleed
        opacity: win.presence

        // A soft shadow under the bottom edge only (the top is off screen).
        Repeater {
            model: 3
            Rectangle {
                required property int index
                readonly property int grow: (index + 1) * 3
                antialiasing: true
                x: -grow
                y: -grow + 6
                width: body.width + 2 * grow
                height: body.height + 2 * grow
                radius: 16 + grow
                color: Qt.rgba(0, 0, 0, 0.30 / 3)
            }
        }

        Rectangle {
            id: panel
            objectName: "islandPanel"
            anchors.fill: parent
            antialiasing: true
            radius: 16
            // The blur (KWin) under a 55 % black tint; without it, a darker, less transparent fill.
            color: win.blurred ? Qt.rgba(0, 0, 0, 0.55) : Qt.rgba(0.06, 0.06, 0.08, 0.94)
            border.width: 1
            border.color: Qt.rgba(1, 1, 1, 0.14)
        }

        // Everything below sits under the bleed: y 0 is the screen edge, or the body's top below a panel.
        Item {
            id: content
            x: 0
            y: win.bleed
            width: body.width
            height: body.height - win.bleed

            // A click on the island (under the buttons and the answer): the ask field opens.
            MouseArea {
                objectName: "islandClick"
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: overlay.islandClick()
            }

            // The dot: a halo for the accent, a core for every state.
            Rectangle {
                visible: win.dot === "accent"
                antialiasing: true
                x: 12
                y: win.headerHeight / 2 - 8
                width: 16
                height: 16
                radius: 8
                color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.25)
            }
            Rectangle {
                id: dotCore
                antialiasing: true
                x: 16
                y: win.headerHeight / 2 - 4
                width: 8
                height: 8
                radius: 4
                color: win.dotColor()
            }

            // The counter: dim, at the right of the header and left of the buttons. The headline gives it room
            // first: the label is cut, the counter is not.
            Text {
                id: counterText
                objectName: "islandCounter"
                visible: win.mode === "line" && win.counter !== ""
                x: content.width - win.rightReserve - implicitWidth
                y: 0
                height: win.headerHeight
                verticalAlignment: Text.AlignVCenter
                text: win.counter
                color: Qt.rgba(1, 1, 1, 0.5)
                font.pixelSize: 14
            }

            // The headline: the current action (bold), the state word, the title or the error.
            Text {
                id: headline
                objectName: "islandHeadline"
                x: 34
                y: 0
                height: win.headerHeight
                width: content.width - 34 - win.rightReserve - (counterText.visible ? counterText.implicitWidth + 12 : 0)
                verticalAlignment: Text.AlignVCenter
                text: win.headline
                elide: Text.ElideRight
                color: Qt.rgba(1, 1, 1, win.bold ? 0.96 : 0.72)
                font.pixelSize: 17
                font.bold: win.bold
            }

            // The remark: the model's last short text before a tool call. One line, elided at the right.
            Text {
                id: remarkText
                objectName: "islandRemark"
                visible: win.mode === "line" && win.remark !== ""
                x: 34
                y: win.headerHeight
                width: content.width - 34 - 16
                height: win.remarkHeight
                verticalAlignment: Text.AlignVCenter
                text: win.remark
                elide: Text.ElideRight
                color: Qt.rgba(1, 1, 1, 0.6)
                font.pixelSize: 14
            }

            // The close mark (answer and idle answer).
            Rectangle {
                id: closeButton
                visible: win.closable
                x: content.width - 40
                y: (win.headerHeight - 28) / 2
                width: 28
                height: 28
                radius: 14
                color: closeArea.containsMouse ? Qt.rgba(1, 1, 1, 0.14) : Qt.rgba(1, 1, 1, 0.07)
                Rectangle {
                    x: 7
                    y: 13
                    width: 14
                    height: 2
                    rotation: 45
                    color: Qt.rgba(1, 1, 1, 0.9)
                }
                Rectangle {
                    x: 7
                    y: 13
                    width: 14
                    height: 2
                    rotation: -45
                    color: Qt.rgba(1, 1, 1, 0.9)
                }
                MouseArea {
                    id: closeArea
                    objectName: "islandClose"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: overlay.islandClose()
                }
            }

            // The play/pause toggle and the stop square: on the expanded line while the agent runs.
            Rectangle {
                id: toggleButton
                visible: win.expanded && win.running && win.mode === "line"
                x: content.width - 40 - 34
                y: (win.headerHeight - 28) / 2
                width: 28
                height: 28
                radius: 14
                color: toggleArea.containsMouse ? Qt.rgba(1, 1, 1, 0.14) : Qt.rgba(1, 1, 1, 0.07)
                Canvas {
                    id: playIcon
                    anchors.fill: parent
                    visible: win.paused
                    onPaint: {
                        var ctx = getContext("2d");
                        ctx.reset();
                        ctx.fillStyle = "rgba(255,255,255,0.92)";
                        ctx.beginPath();
                        ctx.moveTo(10, 7);
                        ctx.lineTo(21, 14);
                        ctx.lineTo(10, 21);
                        ctx.closePath();
                        ctx.fill();
                    }
                }
                Rectangle {
                    visible: !win.paused
                    x: 9
                    y: 8
                    width: 3
                    height: 12
                    color: Qt.rgba(1, 1, 1, 0.92)
                }
                Rectangle {
                    visible: !win.paused
                    x: 16
                    y: 8
                    width: 3
                    height: 12
                    color: Qt.rgba(1, 1, 1, 0.92)
                }
                MouseArea {
                    id: toggleArea
                    objectName: "islandToggle"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: overlay.islandToggle()
                }
            }
            Rectangle {
                id: stopButton
                visible: win.expanded && win.running && win.mode === "line"
                x: content.width - 40
                y: (win.headerHeight - 28) / 2
                width: 28
                height: 28
                radius: 14
                color: stopArea.containsMouse ? Qt.rgba(1, 1, 1, 0.14) : Qt.rgba(1, 1, 1, 0.07)
                Rectangle {
                    x: 8
                    y: 8
                    width: 12
                    height: 12
                    radius: 2
                    color: Qt.rgba(1, 1, 1, 0.92)
                }
                MouseArea {
                    id: stopArea
                    objectName: "islandStop"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: overlay.islandStop()
                }
            }

            // The step list: the last four steps, the newest at the bottom (100, 60, 35, 15 %).
            Item {
                id: listBox
                objectName: "islandSteps"
                visible: win.expanded && win.mode === "line"
                x: 16
                y: win.headerHeight + (remarkText.visible ? win.remarkHeight : 0)
                width: content.width - 32
                height: 4 * 24
                clip: true
                property real slide: 0
                transform: Translate { y: listBox.slide }

                Repeater {
                    model: 4
                    Text {
                        required property int index
                        readonly property int offset: index - (4 - win.rows.length)
                        x: 0
                        y: index * 24
                        width: listBox.width
                        height: 24
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                        text: offset >= 0 ? win.rows[offset] : ""
                        color: Qt.rgba(1, 1, 1, 0.95)
                        font.pixelSize: 16
                        font.bold: index === 3
                        opacity: [0.15, 0.35, 0.60, 1.00][index]
                        Behavior on opacity { NumberAnimation { duration: 200 } }
                    }
                }
            }

            // The answer: the text, scrolled inside when it is longer than the cap.
            Flickable {
                id: flick
                objectName: "islandAnswer"
                visible: win.mode === "answer"
                x: win.textPad
                y: win.headerHeight + 8
                width: win.targetW - 2 * win.textPad
                height: Math.max(0, content.height - win.headerHeight - 8 - 12 - win.footHeight)
                contentWidth: width
                contentHeight: answerText.paintedHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                onVisibleChanged: contentY = 0

                Text {
                    id: answerText
                    width: flick.width
                    text: win.answer
                    wrapMode: Text.WordWrap
                    color: Qt.rgba(1, 1, 1, 0.92)
                    font.pixelSize: 18
                }
            }

            // The follow-up line: a pulsing dot and the words, under the answer, while a take listens.
            // The pulse is the only animation here (the Python frame loop does not run for it).
            Item {
                id: followLine
                objectName: "islandFollowLine"
                visible: win.mode === "answer" && win.followup
                x: win.textPad
                y: content.height - 12 - 24
                width: win.targetW - 2 * win.textPad
                height: 24

                Rectangle {
                    id: followDot
                    x: 0
                    y: 8
                    width: 8
                    height: 8
                    radius: 4
                    antialiasing: true
                    color: win.tint
                    SequentialAnimation on opacity {
                        running: followLine.visible
                        loops: Animation.Infinite
                        NumberAnimation { from: 1.0; to: 0.25; duration: 600; easing.type: Easing.InOutSine }
                        NumberAnimation { from: 0.25; to: 1.0; duration: 600; easing.type: Easing.InOutSine }
                    }
                }
                Text {
                    x: 16
                    y: 0
                    width: followLine.width - 16
                    height: 24
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    text: "Listening for a follow-up\u2026"
                    color: Qt.rgba(1, 1, 1, 0.6)
                    font.pixelSize: 14
                }
            }
        }
    }

    // The hover: the whole island (the bleed included), and its children too. Nothing is grabbed.
    HoverHandler {
        id: hover
        target: body
        onHoveredChanged: overlay.islandHover(hovered)
    }
}
