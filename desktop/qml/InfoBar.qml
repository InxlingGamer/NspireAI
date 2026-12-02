import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// WinUI InfoBar: severity icon, bold title, message, optional action and close.
Rectangle {
    id: root
    property string severity: "info"     // info | success | warning | error
    property string title
    property string message
    property bool closable: true
    property alias action: actionSlot.data
    signal closed()
    function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") }

    Layout.fillWidth: true
    implicitHeight: row.implicitHeight + 24
    radius: 4
    border.width: 1
    border.color: Theme.cardStroke
    color: severity === "success" ? Theme.successBackground
         : severity === "warning" ? Theme.cautionBackground
         : severity === "error" ? Theme.criticalBackground : Theme.infoBackground
    Accessible.role: Accessible.AlertMessage
    Accessible.name: title + ". " + message

    RowLayout {
        id: row
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: 16
        anchors.rightMargin: 8
        spacing: 12

        Glyph {
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: 1
            glyph: root.severity === "success" ? Theme.iconSuccess
                 : root.severity === "warning" ? Theme.iconWarning
                 : root.severity === "error" ? Theme.iconError : Theme.iconInfo
            color: root.severity === "success" ? Theme.success
                 : root.severity === "warning" ? Theme.caution
                 : root.severity === "error" ? Theme.critical : Theme.accent
        }

        Text {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            font.family: uiFont
            font.pixelSize: Theme.body
            color: Theme.text
            wrapMode: Text.Wrap
            textFormat: Text.StyledText
            text: "<b>" + root.esc(root.title) + "</b>" + (root.message ? "&nbsp;&nbsp;" + root.esc(root.message).replace(/\n/g, "<br>") : "")
        }

        Item { id: actionSlot; implicitWidth: childrenRect.width; implicitHeight: childrenRect.height; visible: children.length > 0 }

        ToolButton {
            visible: root.closable
            Layout.alignment: Qt.AlignTop
            implicitWidth: 32
            implicitHeight: 32
            contentItem: Glyph { glyph: Theme.iconClose; font.pixelSize: 12 }
            Accessible.name: "Close"
            onClicked: root.closed()
        }
    }
}
