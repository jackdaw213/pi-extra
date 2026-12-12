// The KDE agent's ask field: under the island, top centre. Only the field: the question and the
// answer are shown by the island (Island.qml), so this window exists only while the field is open.
//
// Keyboard: Exclusive only while the field is open (editing), so the operator can type at once.
// After Enter, or on Esc, the keyboard goes back to the window below (KeyboardInteractivityNone).
// Clicks: the whole panel takes them (it has no transparent margin). Its blur (KWin, the same as the
// island's) is set by overlay.py, with the panel's rounded outline.
//
// overlay.py sets the properties every frame and handles the two calls: overlay.askSubmit(text) on
// Enter and overlay.askHide() on Esc.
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
    property bool editing: false
    property bool blurred: false
    property color tint: "#c08af0"

    readonly property int panelWidth: 640
    readonly property int panelHeight: 66

    width: panelWidth
    height: panelHeight
    visible: false
    color: "transparent"
    flags: Qt.FramelessWindowHint

    LayerShell.Window.screen: outputScreen
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorLeft
    LayerShell.Window.margins.top: marginTop
    LayerShell.Window.margins.left: marginLeft
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: win.editing
    LayerShell.Window.keyboardInteractivity: win.editing
        ? LayerShell.Window.KeyboardInteractivityExclusive
        : LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "game-control-ask"

    onEditingChanged: {
        if (editing) {
            input.text = "";
            win.requestActivate();
            input.forceActiveFocus();
        }
    }

    Rectangle {
        id: panel
        objectName: "askPanel"
        anchors.fill: parent
        antialiasing: true
        radius: 16
        color: win.blurred ? Qt.rgba(0, 0, 0, 0.55) : Qt.rgba(0.06, 0.06, 0.08, 0.94)
        border.width: 1
        border.color: Qt.rgba(1, 1, 1, 0.14)

        // The field.
        Rectangle {
            id: field
            x: 12
            y: 12
            width: panel.width - 24
            height: 42
            radius: 10
            color: Qt.rgba(1, 1, 1, 0.08)
            border.width: 1
            border.color: input.activeFocus ? win.tint : Qt.rgba(1, 1, 1, 0.25)

            TextInput {
                id: input
                anchors.fill: parent
                anchors.margins: 10
                color: Qt.rgba(1, 1, 1, 0.95)
                font.pixelSize: 18
                selectByMouse: true
                clip: true
                focus: win.editing
                onTextChanged: overlay.askTouch()
                onAccepted: {
                    const typed = text.trim();
                    if (typed !== "") {
                        overlay.askSubmit(typed);
                    }
                    text = "";
                }
                Keys.onEscapePressed: overlay.askHide()
            }
            Text {
                visible: input.text === ""
                anchors.left: input.left
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 10
                text: "Ask the agent. Enter sends, Esc hides."
                color: Qt.rgba(1, 1, 1, 0.45)
                font.pixelSize: 18
            }
        }
    }
}
