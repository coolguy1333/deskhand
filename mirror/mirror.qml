import QtQuick
import QtQuick.Window
import org.kde.pipewire as PW
import org.kde.taskmanager as TM

Window {
    id: root
    width: 2560; height: 1440
    visible: true
    title: "Windows for OBS"
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput   // clicks go through it
    property var want: [{}, {}, {}, {}]

    function apply(slots) { want = [0, 1, 2, 3].map(i => slots[i] || {}) }
    function report() {
        let out = []
        for (let i = 0; i < 4; i++) {
            const s = rep.itemAt(i)
            out.push({uuid: s.uuid, output: s.output, w: s.src.streamSize.width, h: s.src.streamSize.height, ready: s.src.ready})
        }
        return JSON.stringify({slots: out})
    }

    Repeater {
        id: rep
        model: 4
        Item {
            id: slot
            required property int index
            readonly property var w: root.want[index] || {}
            readonly property string uuid: w.uuid || ""
            readonly property string output: w.output || ""
            readonly property var crop: w.crop || [0, 0, 0, 0]
            property alias src: src
            x: (index % 2) * 1280; y: Math.floor(index / 2) * 720
            width: 1280; height: 720
            clip: true

            TM.ScreencastingRequest { id: req; uuid: slot.uuid; outputName: slot.output }

            Item {                                   // the part of the source that shows, fitted and pushed to its corner
                readonly property real cw: Math.max(1, src.streamSize.width - slot.crop[0] - slot.crop[2])
                readonly property real ch: Math.max(1, src.streamSize.height - slot.crop[1] - slot.crop[3])
                readonly property real k: Math.min(slot.width / cw, slot.height / ch)
                id: view
                clip: true
                visible: req.nodeId > 0          // (not "has a size": it only connects while visible)
                width: cw * k; height: ch * k
                x: slot.w.h === "right" ? slot.width - width : slot.w.h === "middle" ? (slot.width - width) / 2 : 0
                y: slot.w.v === "bottom" ? slot.height - height : slot.w.v === "middle" ? (slot.height - height) / 2 : 0
                PW.PipeWireSourceItem {
                    id: src
                    nodeId: req.nodeId
                    x: -slot.crop[0] * view.k; y: -slot.crop[1] * view.k
                    width: Math.max(1, streamSize.width * view.k); height: Math.max(1, streamSize.height * view.k)
                }
            }
            Rectangle { anchors.fill: parent; visible: !!slot.w.mark; color: slot.w.mark || "transparent" }
        }
    }
}
