// Keycaps for a key press, or the typing line for typed text, with a caret in the agent colour.
// Upstream: draw_bubble (BUBBLE_SIZE 460 x 48, frame at 8,6, radius 10, 4 shadow layers) and the
// keycaps of draw_bubble (cap padding 9, a 2 px drop shadow, white fill and border). Click-through.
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
    property color tint: "#9b8cff"
    property real alpha: 0
    property string mode: ""
    property var keys: []
    property string typed: ""
    property bool blink: false

    readonly property int pad: 8
    readonly property int frameHeight: 32

    width: 460
    height: 48
    visible: false
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput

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
    LayerShell.Window.scope: "kde-agent-overlay"

    Item {
        id: content
        anchors.fill: parent
        opacity: win.alpha
        visible: win.mode !== ""

        readonly property real frameWidth: win.mode === "text"
            ? typedText.implicitWidth + 2 * win.pad + 6
            : keyRow.implicitWidth + 2 * win.pad

        // Shadow: the frame grown by 2, 4, 6 and 8 px, 0.35 / 6 each (upstream panel()).
        Repeater {
            model: 4
            Rectangle {
                antialiasing: true
                required property int index
                readonly property int grow: (index + 1) * 2
                x: frame.x - grow
                y: frame.y - grow + 4
                width: frame.width + 2 * grow
                height: frame.height + 2 * grow
                radius: frame.radius + grow
                color: Qt.rgba(0, 0, 0, 0.35 / 6)
            }
        }

        Rectangle {
            antialiasing: true
            id: frame
            x: 8
            y: 6
            width: content.frameWidth
            height: win.frameHeight
            radius: 10
            color: Qt.rgba(0.09, 0.09, 0.11, 0.88)
            border.width: 1
            border.color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.55)
        }

        // Keycaps: a drop shadow, a white-tinted fill and a border. "+" between the keys.
        // Children of a Row take no anchors, so each key lays out its own separator and cap.
        Row {
            id: keyRow
            visible: win.mode === "keys"
            x: frame.x + win.pad
            y: frame.y + (win.frameHeight - height) / 2

            Repeater {
                model: win.keys
                delegate: Item {
                    id: keyItem
                    required property string modelData
                    required property int index
                    readonly property real sepWidth: index > 0 ? plusText.implicitWidth + 10 : 0

                    width: sepWidth + cap.width
                    height: 20

                    Text {
                        id: plusText
                        visible: keyItem.index > 0
                        x: 5
                        y: 2
                        text: "+"
                        color: Qt.rgba(1, 1, 1, 0.5)
                        font.pixelSize: 12
                    }
                    Item {
                        id: cap
                        x: keyItem.sepWidth
                        width: capLabel.implicitWidth + 18
                        height: 20
                        Rectangle {
                            antialiasing: true
                            x: 0
                            y: 2
                            width: cap.width
                            height: cap.height
                            radius: 6
                            color: Qt.rgba(0, 0, 0, 0.5)
                        }
                        Rectangle {
                            antialiasing: true
                            x: 0
                            y: 0
                            width: cap.width
                            height: cap.height
                            radius: 6
                            color: Qt.rgba(1, 1, 1, 0.10)
                            border.width: 1
                            border.color: Qt.rgba(1, 1, 1, 0.30)
                        }
                        Text {
                            id: capLabel
                            anchors.centerIn: parent
                            text: keyItem.modelData
                            color: Qt.rgba(1, 1, 1, 0.95)
                            font.pixelSize: 13
                            font.bold: true
                        }
                    }
                }
            }
        }

        // The typing line: the last characters typed, a caret in the agent colour.
        Text {
            id: typedText
            visible: win.mode === "text"
            x: frame.x + win.pad
            anchors.verticalCenter: frame.verticalCenter
            text: win.typed
            color: Qt.rgba(1, 1, 1, 0.95)
            font.pixelSize: 13
        }
        Rectangle {
            antialiasing: true
            visible: win.mode === "text" && win.blink
            x: typedText.x + typedText.implicitWidth + 3
            y: frame.y + win.pad
            width: 2
            height: win.frameHeight - 2 * win.pad
            radius: 1
            color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 1)
        }
    }
}
