// The KDE agent's ask field: under the island, top centre. Only the field: the question and the
// answer are shown by the island (Island.qml), so this window exists only while the field is open.
//
// Keyboard: a game keeps it. The field asks for the keyboard only when it is open with the keyboard
// (editing): opened by `kde-agent toggle` or by a click on the island. A hover never opens it. After
// Enter, or on Esc, the keyboard goes back to the window below.
// Hover: the field reports the pointer (overlay.askHover). A click on it (overlay.askFocus) gives it the
// keyboard again.
// Clicks: the whole panel takes them (it has no transparent margin). Its blur (KWin, the same as the
// island's) is set by overlay.py, with the panel's rounded outline.
//
// overlay.py sets the properties every frame and handles the calls: overlay.askSubmit(text) on Enter,
// overlay.askHide() on Esc, overlay.askTouch() and overlay.askHasText(bool) on each edit.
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
    // A layer-shell margin is double-buffered: KWin applies it on the next surface commit, and Qt commits
    // only when it renders. A margin change alone renders nothing, so ask for a frame.
    onMarginTopChanged: win.update()
    onMarginLeftChanged: win.update()
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: win.editing
    LayerShell.Window.keyboardInteractivity: win.editing
        ? LayerShell.Window.KeyboardInteractivityExclusive
        : LayerShell.Window.KeyboardInteractivityOnDemand
    LayerShell.Window.scope: "kde-agent-ask"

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

        // The pointer on the field (passive: the text field below still gets its clicks).
        HoverHandler {
            onHoveredChanged: overlay.askHover(hovered)
        }
        // A click gives the field the keyboard, whatever the compositor did with OnDemand.
        TapHandler {
            onTapped: overlay.askFocus()
        }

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
                onTextChanged: {
                    overlay.askTouch();
                    overlay.askHasText(text.length > 0);
                }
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
