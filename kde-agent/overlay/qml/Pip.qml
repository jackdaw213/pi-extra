// The picture-in-picture player: one video in a corner (default bottom right), on the layer above the
// windows. QtMultimedia plays the progressive stream URL that yt-dlp resolved. The window takes no
// keyboard and no clicks (click-through), so the game keeps its focus and its input. overlay.py
// sets `source`, `playId` (a new value starts the stream again, also for the same URL), `paused`,
// `corner`, `hidden` (true during a screen capture: the picture is hidden, the sound goes on) and
// `videoWidth` and `videoHeight` (854x480 by default; the operator can make it bigger).
//
// A player error loads the stream again after `retryDelay` ms, at most `maxRetries` times per source.
// A retry after an error in the middle of the video seeks back to the last position once it loads.
// The window reports to the daemon through overlay.pipEvent(state, text, url): "playing" once the
// video plays (the first frame, or PlayingState with BufferedMedia), "error" when the retries fail.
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
    property int playId: 0
    property bool paused: false
    property string corner: "br"
    property bool hidden: false
    property int margin: 24

    // The size of the player: 854x480 by default, the operator's size otherwise (overlay.py sets it).
    property int videoWidth: 854
    property int videoHeight: 480

    // Retries after a player error. The tests shorten retryDelay.
    property int retryDelay: 1500
    property int maxRetries: 4
    property int retries: 0
    // Milliseconds: the last position while the video played, and the position to seek to once a retry loads.
    property int lastPosition: 0
    property int resumeAt: 0
    // Reports sent for the current source (each once).
    property bool frameSeen: false
    property bool playingSent: false
    property bool errorSent: false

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
    LayerShell.Window.scope: "kde-agent-pip"

    // Loads `win.source` from the start: a new source, or the same one played again (playId), or a retry.
    function load() {
        win.retries = 0;
        win.lastPosition = 0;
        win.resumeAt = 0;
        win.frameSeen = false;
        win.playingSent = false;
        win.errorSent = false;
        retryTimer.stop();
        player.source = win.source;  // "" stops the player
        if (win.source !== "" && !win.paused) {
            player.play();
        }
    }

    function report(state, text) {
        if (typeof overlay !== "undefined") {
            overlay.pipEvent(state, text, win.source);
        }
    }

    function checkPlaying() {
        if (win.playingSent || win.errorSent || win.source === "") {
            return;
        }
        if (player.playbackState === MediaPlayer.PlayingState && (player.mediaStatus === MediaPlayer.BufferedMedia || win.frameSeen)) {
            win.playingSent = true;
            win.report("playing", "");
        }
    }

    // The seek back to the position of a failed video: once the stream can seek (a seek before that is lost).
    function seekToResume() {
        if (win.resumeAt > 0 && player.seekable && player.playbackState === MediaPlayer.PlayingState) {
            player.setPosition(win.resumeAt);
            win.resumeAt = 0;
        }
    }

    function playerFailed(text) {
        if (win.source === "" || win.errorSent) {
            return;
        }
        if (win.lastPosition > 0) {
            win.resumeAt = win.lastPosition;
        }
        if (retryTimer.running) {
            return;
        }
        if (win.retries < win.maxRetries) {
            win.retries += 1;
            retryTimer.start();
            return;
        }
        win.errorSent = true;
        win.report("error", text !== "" ? text : "the video did not open");
    }

    onSourceChanged: win.load()
    onPlayIdChanged: win.load()

    onPausedChanged: {
        if (win.paused) {
            player.pause();
        } else if (win.source !== "") {
            player.play();
        }
    }

    Timer {
        id: retryTimer
        interval: win.retryDelay
        repeat: false
        onTriggered: {
            if (win.source === "") {
                return;
            }
            player.source = "";
            player.source = win.source;
            if (!win.paused) {
                player.play();
            }
        }
    }

    MediaPlayer {
        id: player
        videoOutput: picture
        audioOutput: AudioOutput {}
        autoPlay: true

        onMediaStatusChanged: {
            // A new stream starts playing by itself; a paused one loads and waits.
            if (player.mediaStatus === MediaPlayer.LoadedMedia && win.paused) {
                player.pause();
            }
            win.seekToResume();
            win.checkPlaying();
        }

        onSeekableChanged: win.seekToResume()

        onPlaybackStateChanged: {
            win.seekToResume();
            win.checkPlaying();
        }

        // Zero is skipped: a source reset reports it while the state still says Playing.
        onPositionChanged: {
            if (player.playbackState === MediaPlayer.PlayingState && player.position > 0) {
                win.lastPosition = player.position;
            }
        }

        onErrorOccurred: (error, errorString) => win.playerFailed(errorString)
    }

    Connections {
        target: picture.videoSink
        function onVideoFrameChanged() {
            win.frameSeen = true;
            win.checkPlaying();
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
