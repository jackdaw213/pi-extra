// The Pi status pill, top centre. Our own panel in the style of upstream's pill (dark rounded
// body, hairline border, soft shadow, agent-coloured dot) at about 1.3 times its font size. It
// shows the state, the last lines of thinking and text, the current step or the takeover
// countdown, and two buttons: Pause/Resume and Stop.
//
// The panel does not pulse: its opacity is `presence`, which overlay.py moves only while the pill
// fades in or out. Only the pill rectangle takes clicks: overlay.py sets the window mask to the
// content rectangle. Clicks go to the overlay's pill-events socket through the `overlay` object.
import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py. The window's top-left, relative to its output.
    property var outputScreen: null
    property int marginTop: 0
    property int marginLeft: 0

    // Updated every frame.
    property real presence: 0
    property string pillState: "idle"
    property bool paused: false
    property string stream: ""
    property string step: ""
    property string note: ""
    property int takeover: 0
    property color tint: "#c08af0"

    readonly property int shadow: 14
    readonly property int contentWidth: 760
    readonly property int contentHeight: 160
    // The body font. The buttons use the same size and family.
    readonly property int bodySize: 17
    readonly property color amber: "#f2c14e"

    width: contentWidth + 2 * shadow
    height: contentHeight + 2 * shadow
    visible: false
    color: "transparent"
    flags: Qt.FramelessWindowHint

    LayerShell.Window.screen: outputScreen
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorLeft
    LayerShell.Window.margins.top: marginTop
    LayerShell.Window.margins.left: marginLeft
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "game-control-overlay"

    // A button of the header: a dark translucent capsule with a hairline border and white text,
    // like the panel. Hover lightens it, a press lightens it more. The colour changes are short
    // transitions on user input, not loops. No scale transform: it would soften the rounded edges.
    component PillButton: Rectangle {
        id: button
        property string label: ""
        signal activated()

        readonly property bool hovered: area.containsMouse
        readonly property bool down: area.pressed

        antialiasing: true
        height: 30
        width: caption.implicitWidth + 28
        radius: height / 2
        color: down ? Qt.rgba(1, 1, 1, 0.20) : (hovered ? Qt.rgba(1, 1, 1, 0.13) : Qt.rgba(1, 1, 1, 0.07))
        border.width: 1
        border.color: hovered ? Qt.rgba(1, 1, 1, 0.28) : Qt.rgba(1, 1, 1, 0.16)
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }

        Text {
            id: caption
            anchors.centerIn: parent
            text: button.label
            color: Qt.rgba(1, 1, 1, 0.92)
            font.pixelSize: win.bodySize
            font.weight: Font.Medium
        }
        MouseArea {
            id: area
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: button.activated()
        }
    }

    Item {
        id: body
        objectName: "pillBody"
        x: win.shadow
        y: win.shadow
        width: win.contentWidth
        height: win.contentHeight
        opacity: win.presence

        // Shadow: the body grown by 2, 4, 6 and 8 px, 0.35 / 6 each, 4 px down (upstream panel()).
        Repeater {
            model: 4
            Rectangle {
                required property int index
                readonly property int grow: (index + 1) * 2
                antialiasing: true
                x: -grow
                y: -grow + 4
                width: body.width + 2 * grow
                height: body.height + 2 * grow
                radius: 18 + grow
                color: Qt.rgba(0, 0, 0, 0.35 / 6)
            }
        }

        Rectangle {
            id: panel
            anchors.fill: parent
            antialiasing: true
            radius: 18
            color: Qt.rgba(0.09, 0.09, 0.11, 0.86)
            border.width: 1
            border.color: Qt.rgba(1, 1, 1, 0.12)
        }

        // The agent dot (upstream: a halo of radius 8 at 25 %, a core of radius 4).
        Rectangle {
            antialiasing: true
            x: 14
            y: 17
            width: 16
            height: 16
            radius: 8
            color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.25)
        }
        Rectangle {
            antialiasing: true
            x: 18
            y: 21
            width: 8
            height: 8
            radius: 4
            color: win.tint
        }

        // Header: "Pi", the state, and the buttons on the right.
        Text {
            id: title
            x: 36
            y: 14
            text: "Pi"
            color: Qt.rgba(1, 1, 1, 0.95)
            font.pixelSize: 18
            font.bold: true
        }
        Text {
            id: stateLabel
            x: title.x + title.implicitWidth + 10
            y: title.y
            text: win.pillState
            color: Qt.rgba(1, 1, 1, 0.6)
            font.pixelSize: 18
        }
        Row {
            x: panel.width - width - 14
            y: 10
            spacing: 8
            PillButton {
                label: win.paused ? "Resume" : "Pause"
                onActivated: overlay.pillEvent(win.paused ? "resume" : "pause")
            }
            PillButton {
                label: "Stop"
                onActivated: overlay.pillEvent("stop")
            }
        }

        // The stream of thinking and text: the last three lines, bottom aligned.
        Text {
            id: streamText
            x: 16
            y: 50
            width: panel.width - 32
            height: 66
            clip: true
            wrapMode: Text.WordWrap
            lineHeightMode: Text.FixedHeight
            lineHeight: 22
            verticalAlignment: Text.AlignBottom
            text: win.stream
            color: Qt.rgba(1, 1, 1, 0.72)
            font.pixelSize: win.bodySize
        }

        // The step, the takeover countdown, or the note of the state.
        Text {
            id: stepText
            x: 16
            y: 126
            width: panel.width - 32
            elide: Text.ElideRight
            text: win.takeover > 0
                ? "No input detected \u2014 resuming in " + win.takeover + " s"
                : (win.step !== "" ? "\u203a " + win.step : win.note)
            color: win.takeover > 0 ? win.amber : Qt.rgba(1, 1, 1, 0.85)
            font.pixelSize: win.bodySize
        }
    }
}
