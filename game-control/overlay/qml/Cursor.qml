// The software cursor of one output: a white-rimmed arrowhead in a fog tinted with the agent
// colour, a soft shadow, a click ripple. Upstream: draw::cursor_sprite (tip at the sprite
// centre, CURSOR_SIZE 112), draw_sprite (rotation about the tip, press scale 0.88) and the ring
// of the pulse. Click-through. Moving the cursor only moves the window (layer-shell margins).
import QtQuick
import QtQuick.Window
import QtQuick.Shapes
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

    // Upstream constants: the arrow outline relative to the tip, the rim and body insets, the fog centre.
    readonly property var arrowPath: [Qt.point(56, 56), Qt.point(75, 61.2), Qt.point(67, 65.6), Qt.point(64, 74.5), Qt.point(56, 56)]
    readonly property var shadowPath: [Qt.point(56, 57.4), Qt.point(75, 62.6), Qt.point(67, 67.0), Qt.point(64, 75.9), Qt.point(56, 57.4)]
    readonly property color rimColor: Qt.rgba(0.97, 0.97, 0.98, 1)
    readonly property color bodyColor: Qt.rgba(tint.r * 0.62, tint.g * 0.62, tint.b * 0.62, 1)

    function smoothstep(a, b, x) {
        const t = Math.min(Math.max((x - a) / (b - a), 0), 1);
        return t * t * (3 - 2 * t);
    }

    // The fog: two gaussians of the tint, faded out inside the sprite (upstream cursor_sprite).
    function fogColor(d) {
        const f = (0.36 * Math.exp(-Math.pow(d / 17, 2)) + 0.09 * Math.exp(-Math.pow(d / 30, 2))) * (1 - smoothstep(26, 44, d));
        const mix = (c) => c + (1 - c) * 0.35;
        return Qt.rgba(mix(tint.r), mix(tint.g), mix(tint.b), f);
    }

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
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "game-control-overlay"

    Item {
        id: sprite
        x: win.tipX - win.half
        y: win.tipY - win.half
        width: win.spriteSize
        height: win.spriteSize
        opacity: win.alpha
        rotation: win.angle
        scale: win.pressScale
        transformOrigin: Item.Center

        Shape {
            anchors.fill: parent
            ShapePath {
                strokeColor: "transparent"
                fillGradient: RadialGradient {
                    centerX: 56 + 8
                    centerY: 56 + 8.5
                    centerRadius: 44
                    focalX: 56 + 8
                    focalY: 56 + 8.5
                    GradientStop { position: 0 / 44; color: win.fogColor(0) }
                    GradientStop { position: 4 / 44; color: win.fogColor(4) }
                    GradientStop { position: 8 / 44; color: win.fogColor(8) }
                    GradientStop { position: 12 / 44; color: win.fogColor(12) }
                    GradientStop { position: 16 / 44; color: win.fogColor(16) }
                    GradientStop { position: 20 / 44; color: win.fogColor(20) }
                    GradientStop { position: 24 / 44; color: win.fogColor(24) }
                    GradientStop { position: 28 / 44; color: win.fogColor(28) }
                    GradientStop { position: 32 / 44; color: win.fogColor(32) }
                    GradientStop { position: 36 / 44; color: win.fogColor(36) }
                    GradientStop { position: 40 / 44; color: win.fogColor(40) }
                    GradientStop { position: 1.0; color: win.fogColor(44) }
                }
                PathRectangle { x: 0; y: 0; width: win.spriteSize; height: win.spriteSize }
            }
        }

        // The soft shadow: the arrow grown by 1.2 to 5.4 px in four translucent layers.
        Shape {
            anchors.fill: parent
            ShapePath {
                fillColor: Qt.rgba(0, 0, 0, 0.095)
                strokeColor: Qt.rgba(0, 0, 0, 0.095)
                strokeWidth: 2 * 1.2
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.shadowPath }
            }
            ShapePath {
                fillColor: Qt.rgba(0, 0, 0, 0.095)
                strokeColor: Qt.rgba(0, 0, 0, 0.095)
                strokeWidth: 2 * 2.6
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.shadowPath }
            }
            ShapePath {
                fillColor: Qt.rgba(0, 0, 0, 0.095)
                strokeColor: Qt.rgba(0, 0, 0, 0.095)
                strokeWidth: 2 * 4.0
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.shadowPath }
            }
            ShapePath {
                fillColor: Qt.rgba(0, 0, 0, 0.095)
                strokeColor: Qt.rgba(0, 0, 0, 0.095)
                strokeWidth: 2 * 5.4
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.shadowPath }
            }
        }

        // The arrow: the rim is the outline grown by 2.2 (the corner radius), the body by 0.5.
        Shape {
            anchors.fill: parent
            ShapePath {
                fillColor: win.rimColor
                strokeColor: win.rimColor
                strokeWidth: 2 * 2.2
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.arrowPath }
            }
            ShapePath {
                fillColor: win.bodyColor
                strokeColor: win.bodyColor
                strokeWidth: 2 * (2.2 - 1.7)
                joinStyle: ShapePath.RoundJoin
                PathPolyline { path: win.arrowPath }
            }
        }
    }

    // The click ripple, centred on the pulse point (window coordinates). The border sits inside
    // the rectangle, so the outer edge is 1.25 px beyond the ring radius.
    Rectangle {
        visible: win.ringOn && win.ringR > 0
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
