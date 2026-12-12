// The KDE agent's ask panel: under the status pill, top centre. One field to type a question (only
// while it is open), then the question and the answer, scrolled to the last line.
//
// Keyboard: Exclusive only while the field is open (editing), so the operator can type at once.
// After Enter, or on Esc, the keyboard goes back to the window below (KeyboardInteractivityNone).
// Clicks: the whole panel takes them (no mask). It is only as tall as its content.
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
    property string question: ""
    property string answer: ""
    property bool busy: false
    property color tint: "#c08af0"

    readonly property int shadow: 14
    readonly property int contentWidth: 760
    readonly property int maxAnswerHeight: 300
    readonly property color amber: "#f2c14e"

    width: contentWidth + 2 * shadow
    height: body.height + 2 * shadow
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

    Item {
        id: body
        x: win.shadow
        y: win.shadow
        width: win.contentWidth
        height: column.height + 24

        // Shadow: the body grown by 2, 4, 6 and 8 px, as the pill draws it.
        Repeater {
            model: 4
            Rectangle {
                required property int index
                readonly property int grow: (index + 1) * 2
                x: -grow
                y: -grow + 4
                width: body.width + 2 * grow
                height: body.height + 2 * grow
                radius: 18 + grow
                color: Qt.rgba(0, 0, 0, 0.35 / 6)
            }
        }

        Rectangle {
            anchors.fill: parent
            radius: 18
            color: Qt.rgba(0.09, 0.09, 0.11, 0.86)
            border.width: 1
            border.color: Qt.rgba(1, 1, 1, 0.12)
        }

        Column {
            id: column
            x: 16
            y: 12
            width: body.width - 32
            spacing: 8

            // The field: only while it is open.
            Rectangle {
                id: field
                visible: win.editing
                width: parent.width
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

            // The question, the answer (scrolled to its last line), and the state.
            Text {
                visible: win.question !== ""
                width: parent.width
                text: "\u203a " + win.question
                elide: Text.ElideRight
                color: Qt.rgba(1, 1, 1, 0.6)
                font.pixelSize: 17
            }

            Flickable {
                id: flick
                visible: win.answer !== ""
                width: parent.width
                height: Math.min(win.maxAnswerHeight, answerText.paintedHeight)
                contentWidth: width
                contentHeight: answerText.paintedHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                onContentHeightChanged: contentY = Math.max(0, contentHeight - height)

                Text {
                    id: answerText
                    width: flick.width
                    text: win.answer
                    wrapMode: Text.WordWrap
                    color: Qt.rgba(1, 1, 1, 0.9)
                    font.pixelSize: 18
                    lineHeight: 1.15
                    lineHeightMode: Text.ProportionalHeight
                }
            }

            Text {
                visible: win.busy
                width: parent.width
                text: "Working\u2026"
                color: win.amber
                font.pixelSize: 16
            }
        }
    }
}
