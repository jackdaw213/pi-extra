// The guide's result cards: a horizontal strip under the status pill, numbered 1..N (the operator
// says the number). Each card: a thumbnail (loaded asynchronously), a big number, the title (two
// lines), the channel and the duration. Click-through and no keyboard: nothing here takes focus or
// clicks from the game. overlay.py sets the items and the sizes; scene_guide.py decides when to hide.
import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py. The window's top-left, relative to its output.
    property var outputScreen: null
    property int marginTop: 0
    property int marginLeft: 0

    // Updated by overlay.py.
    property var items: []
    property int cardWidth: 240
    property int cardHeight: 230
    property int cardGap: 14
    property color tint: "#c08af0"

    readonly property int thumbHeight: 135

    width: Math.max(1, items.length * cardWidth + Math.max(0, items.length - 1) * cardGap)
    height: cardHeight
    visible: items.length > 0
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
    LayerShell.Window.scope: "kde-agent-cards"

    Row {
        spacing: win.cardGap

        Repeater {
            model: win.items

            Rectangle {
                id: card
                required property var modelData

                width: win.cardWidth
                height: win.cardHeight
                antialiasing: true
                radius: 14
                clip: true
                color: Qt.rgba(0.09, 0.09, 0.11, 0.86)
                border.width: 1
                border.color: Qt.rgba(1, 1, 1, 0.12)

                // The thumbnail. Decoded at the card's size, loaded off the GUI thread.
                Rectangle {
                    x: 0
                    y: 0
                    width: parent.width
                    height: win.thumbHeight
                    color: Qt.rgba(1, 1, 1, 0.05)

                    Image {
                        anchors.fill: parent
                        source: card.modelData.thumb || ""
                        asynchronous: true
                        cache: true
                        fillMode: Image.PreserveAspectCrop
                        sourceSize.width: 480
                        sourceSize.height: 270
                    }
                }

                // The big number: the word the operator says ("video three").
                Rectangle {
                    x: 10
                    y: 10
                    width: 58
                    height: 58
                    radius: 29
                    antialiasing: true
                    color: Qt.rgba(0, 0, 0, 0.66)
                    border.width: 2
                    border.color: win.tint

                    Text {
                        anchors.centerIn: parent
                        text: card.modelData.n
                        color: Qt.rgba(1, 1, 1, 0.98)
                        font.pixelSize: 42
                        font.bold: true
                    }
                }

                Text {
                    x: 12
                    y: win.thumbHeight + 8
                    width: parent.width - 24
                    height: 44
                    text: card.modelData.title || ""
                    wrapMode: Text.WordWrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    color: Qt.rgba(1, 1, 1, 0.95)
                    font.pixelSize: 16
                    font.weight: Font.Medium
                }

                Text {
                    x: 12
                    y: parent.height - 28
                    width: parent.width - 24
                    elide: Text.ElideRight
                    text: (card.modelData.channel || "")
                        + ((card.modelData.duration || "") !== "" ? "  \u00b7  " + card.modelData.duration : "")
                    color: Qt.rgba(1, 1, 1, 0.6)
                    font.pixelSize: 14
                }
            }
        }
    }
}
