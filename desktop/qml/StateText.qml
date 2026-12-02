import QtQuick

// A state: colored dot + text label (color never alone).
Row {
    id: root
    property string text
    property string tone: "neutral"   // neutral | success | caution | critical | progress
    spacing: 8
    Accessible.role: Accessible.StaticText
    Accessible.name: text

    Rectangle {
        width: 8; height: 8; radius: 4
        anchors.verticalCenter: parent.verticalCenter
        color: root.tone === "success" ? Theme.success
             : root.tone === "caution" ? Theme.caution
             : root.tone === "critical" ? Theme.critical
             : root.tone === "progress" ? Theme.accent : Theme.neutral
    }
    Text {
        text: root.text
        font.family: uiFont
        font.pixelSize: Theme.body
        color: Theme.text
        anchors.verticalCenter: parent.verticalCenter
    }
}
