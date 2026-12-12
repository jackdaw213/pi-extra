// One edge glow strip of one output. Upstream: draw::edge_glow with the same stops
// (0.55 at the screen edge, 0.18 at 35 %, 0 at the inner end). Click-through.
import QtQuick
import QtQuick.Window
import QtQuick.Shapes
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py when the window is created.
    property var outputScreen: null
    property string side: "top"
    property int outputWidth: 0
    property int outputHeight: 0
    property int thickness: 26

    // Updated every frame. The island's span on the top strip (window x, from gapStart to gapEnd) is left
    // empty, so the glow does not cover the island. -1 means no gap: the strip is whole.
    property real gapStart: -1
    property real gapEnd: -1
    property color tint: "#9b8cff"
    property real alpha: 0

    readonly property bool gapped: gapStart >= 0 && gapEnd > gapStart

    readonly property bool horizontal: side === "top" || side === "bottom"
    // The gradient runs from the screen edge (strong) inwards.
    readonly property real gx1: side === "right" ? width : 0
    readonly property real gy1: side === "bottom" ? height : 0
    readonly property real gx2: side === "left" ? width : 0
    readonly property real gy2: side === "top" ? height : 0

    width: horizontal ? outputWidth : thickness
    height: horizontal ? thickness : outputHeight
    visible: false
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput

    LayerShell.Window.screen: outputScreen
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: side === "top" ? (LayerShell.Window.AnchorTop | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight)
        : side === "bottom" ? (LayerShell.Window.AnchorBottom | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight)
        : side === "left" ? (LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom)
        : (LayerShell.Window.AnchorRight | LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom)
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "game-control-overlay"

    // Two paths when there is a gap: the part before it and the part after it. Without one, the first is
    // the whole strip and the second has no width.
    Shape {
        anchors.fill: parent

        ShapePath {
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: win.gx1
                y1: win.gy1
                x2: win.gx2
                y2: win.gy2
                GradientStop { position: 0.0; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.55 * win.alpha) }
                GradientStop { position: 0.35; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.18 * win.alpha) }
                GradientStop { position: 1.0; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.0) }
            }
            PathRectangle { x: 0; y: 0; width: win.gapped ? win.gapStart : win.width; height: win.height }
        }
        ShapePath {
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: win.gx1
                y1: win.gy1
                x2: win.gx2
                y2: win.gy2
                GradientStop { position: 0.0; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.55 * win.alpha) }
                GradientStop { position: 0.35; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.18 * win.alpha) }
                GradientStop { position: 1.0; color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, 0.0) }
            }
            PathRectangle { x: win.gapped ? win.gapEnd : win.width; y: 0; width: win.gapped ? win.width - win.gapEnd : 0; height: win.height }
        }
    }
}
