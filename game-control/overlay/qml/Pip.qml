// The picture-in-picture player: one video in a corner (default bottom right), on the layer above the
// windows. QtMultimedia plays the progressive stream URL that yt-dlp resolved. The window takes no
// keyboard and no clicks (click-through), so the game keeps its focus and its input. overlay.py
// sets `source`, `paused`, `corner` and `hidden` (true during a screen capture: the picture is hidden,
// the sound goes on).
import QtQuick
import QtQuick.Window
import QtMultimedia
import org.kde.layershell as LayerShell

Window {
    id: win

    // Set by overlay.py. The output the player sits on.
    property var outputScreen: null

    // Updated by overlay.py.
    property string source: ""
    property bool paused: false
    property string corner: "br"
    property bool hidden: false
    property int margin: 24

    readonly property int videoWidth: 400
    readonly property int videoHeight: 225

    width: videoWidth
    height: videoHeight
    visible: source !== "" && !hidden
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput

    LayerShell.Window.screen: outputScreen
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: win.corner === "tl" ? (LayerShell.Window.AnchorTop | LayerShell.Window.AnchorLeft)
        : win.corner === "tr" ? (LayerShell.Window.AnchorTop | LayerShell.Window.AnchorRight)
        : win.corner === "bl" ? (LayerShell.Window.AnchorBottom | LayerShell.Window.AnchorLeft)
        : (LayerShell.Window.AnchorBottom | LayerShell.Window.AnchorRight)
    LayerShell.Window.margins.top: win.corner.charAt(0) === "t" ? win.margin : 0
    LayerShell.Window.margins.bottom: win.corner.charAt(0) === "b" ? win.margin : 0
    LayerShell.Window.margins.left: win.corner.charAt(1) === "l" ? win.margin : 0
    LayerShell.Window.margins.right: win.corner.charAt(1) === "r" ? win.margin : 0
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.scope: "game-control-pip"

    MediaPlayer {
        id: player
        source: win.source
        videoOutput: picture
        audioOutput: AudioOutput {}
        autoPlay: true

        onMediaStatusChanged: {
            // A new stream starts playing by itself; a paused one loads and waits.
            if (mediaStatus === MediaPlayer.LoadedMedia && win.paused) {
                player.pause();
            }
        }
    }

    onPausedChanged: {
        if (win.paused) {
            player.pause();
        } else if (win.source !== "") {
            player.play();
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: 10
        antialiasing: true
        clip: true
        color: "black"
        border.width: 1
        border.color: Qt.rgba(1, 1, 1, 0.18)

        VideoOutput {
            id: picture
            anchors.fill: parent
            fillMode: VideoOutput.PreserveAspectFit
        }
    }
}
