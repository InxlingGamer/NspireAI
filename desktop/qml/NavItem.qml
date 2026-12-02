import QtQuick
import QtQuick.Controls

// A NavigationView item: icon + label, accent pill when selected.
AbstractButton {
    id: root
    property string glyph
    property bool selected: false
    implicitHeight: 36
    implicitWidth: 200
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.PageTab
    Accessible.name: text
    Accessible.selected: selected

    background: Rectangle {
        radius: 4
        color: root.down ? Theme.subtlePressed
             : (root.selected || root.hovered) ? Theme.subtleHover : "transparent"
        border.width: root.visualFocus ? 2 : 0
        border.color: Theme.text

        Rectangle {
            visible: root.selected
            width: 3; height: 16; radius: 1.5
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
    }

    contentItem: Row {
        leftPadding: 16
        spacing: 16
        Glyph {
            glyph: root.glyph
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            text: root.text
            font.family: uiFont
            font.pixelSize: Theme.body
            color: Theme.text
            anchors.verticalCenter: parent.verticalCenter
        }
    }
}
