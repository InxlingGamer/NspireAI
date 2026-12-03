import QtQuick
import QtQuick.Layouts

// A Windows 11 Settings card: icon, title, description, control on the right.
Rectangle {
    id: root
    property string glyph
    property string title
    property string description
    property color descriptionColor: Theme.textSecondary
    // Tall cards (an editor below the text) keep the icon level with the title.
    property bool glyphAtTop: false
    property bool wrapTitle: false
    default property alias trailing: trailingRow.data
    property alias extra: extraColumn.data

    Layout.fillWidth: true
    implicitHeight: Math.max(68, column.implicitHeight + 24)
    radius: 4
    color: Theme.card
    border.color: Theme.cardStroke
    border.width: 1
    Accessible.role: Accessible.Grouping
    Accessible.name: title

    RowLayout {
        id: column
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        anchors.topMargin: 12
        anchors.bottomMargin: 12
        spacing: 16

        Glyph {
            glyph: root.glyph
            visible: root.glyph !== ""
            Layout.preferredWidth: 20
            font.pixelSize: 18
            Layout.alignment: root.glyphAtTop ? Qt.AlignTop : Qt.AlignVCenter
            Layout.topMargin: root.glyphAtTop ? 1 : 0
        }

        ColumnLayout {
            id: extraColumn
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 2
            Text {
                text: root.title
                Layout.fillWidth: true
                font.family: uiFont
                font.pixelSize: Theme.body
                color: Theme.text
                elide: root.wrapTitle ? Text.ElideNone : Text.ElideRight
                wrapMode: root.wrapTitle ? Text.Wrap : Text.NoWrap
            }
            Text {
                text: root.description
                visible: text !== ""
                Layout.fillWidth: true
                font.family: uiFont
                font.pixelSize: Theme.caption
                color: root.descriptionColor
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
            }
        }

        RowLayout {
            id: trailingRow
            spacing: 8
            Layout.alignment: Qt.AlignVCenter | Qt.AlignRight
        }
    }
}
