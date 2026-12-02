import QtQuick

// One icon from the system icon font, 16 px by default.
Text {
    property alias glyph: root.text
    id: root
    font.family: iconFont
    font.pixelSize: 16
    color: Theme.text
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    Accessible.ignored: true
}
