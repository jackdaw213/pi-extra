// The software cursor of one output: a white-rimmed arrowhead in a fog tinted with the agent
// colour, a soft shadow, a click ripple. Upstream: draw::cursor_sprite (tip at the sprite
// centre, CURSOR_SIZE 112), draw_sprite (rotation about the tip, press scale 0.88) and the ring
// of the pulse. Click-through. Moving the cursor only moves the window (layer-shell margins).
//
// The sprite is a bitmap from the overlay's image provider (sprite.py: upstream's per-pixel
// anti-aliased formula, computed once per colour). Shapes on a layer-shell surface have no
// anti-aliasing of their own, so the arrow is not drawn with Shape.
import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py. The window's top-left, relative to its output.
    property var outputScreen: null
    property int marginTop: 0
    property int marginLeft: 0

    // The arrow tip inside the window: the window is clamped to its output, so the tip can sit off centre.
    property real tipX: 56
    property real tipY: 56

    // Updated every frame.
    property string sprite: ""
    property color tint: "#9b8cff"
    property real alpha: 0
    property real angle: 0
    property real pressScale: 1
    property bool ringOn: false
    property real ringX: 0
    property real ringY: 0
    property real ringR: 0
    property real ringAlpha: 0

    readonly property real spriteSize: 112
    readonly property real half: 56

    width: spriteSize
    height: spriteSize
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

    // The sprite: centred on the tip, turned and scaled about it, faded as a whole.
    Image {
        id: arrow
        objectName: "arrow"
        x: win.tipX - win.half
        y: win.tipY - win.half
        width: win.spriteSize
        height: win.spriteSize
        source: win.sprite
        smooth: true
        mipmap: true
        opacity: win.alpha
        rotation: win.angle
        scale: win.pressScale
        transformOrigin: Item.Center
    }

    // The click ripple, centred on the pulse point (window coordinates). The border sits inside
    // the rectangle, so the outer edge is 1.25 px beyond the ring radius.
    Rectangle {
        visible: win.ringOn && win.ringR > 0
        antialiasing: true
        x: win.ringX - win.ringR - 1.25
        y: win.ringY - win.ringR - 1.25
        width: 2 * (win.ringR + 1.25)
        height: width
        radius: width / 2
        color: "transparent"
        border.width: 2.5
        border.color: Qt.rgba(win.tint.r, win.tint.g, win.tint.b, win.ringAlpha)
    }
}
