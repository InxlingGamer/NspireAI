import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Item {
    id: page
    property bool active: false
    onActiveChanged: if (active) app.refreshLog()

    Timer {
        running: page.active
        interval: 1000
        repeat: true
        onTriggered: app.refreshLog()
    }

    readonly property var lines: {
        const needle = filter.text.toLowerCase()
        return app.log.filter(line => (!problems.checked || line.problem)
                                      && (needle === "" || line.text.toLowerCase().indexOf(needle) >= 0))
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 36
        anchors.rightMargin: 36
        anchors.bottomMargin: 24
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            TextField {
                id: filter
                Layout.fillWidth: true
                Layout.minimumWidth: 120
                Layout.maximumWidth: 280
                placeholderText: "Filter"
                Accessible.name: "Filter the log"
            }
            CheckBox {
                id: problems
                text: "Only problems"
            }
            Item { Layout.fillWidth: true; Layout.minimumWidth: 0 }
            Button {
                text: "Copy diagnostics"
                onClicked: app.copyDiagnostics()
                ToolTip.visible: hovered
                ToolTip.delay: 600
                ToolTip.text: "Status, versions and the last 200 log lines, for asking for help. No sign-in tokens."
            }
            Button {
                text: "Open in Notepad"
                onClicked: app.openLog()
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: 4
            color: Theme.codeBackground
            border.color: Theme.cardStroke

            ListView {
                id: view
                anchors.fill: parent
                anchors.margins: 1
                clip: true
                model: page.lines
                boundsBehavior: Flickable.StopAtBounds
                property bool follow: true
                onMovementEnded: follow = atYEnd
                onCountChanged: if (follow) Qt.callLater(positionViewAtEnd)
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                Accessible.name: "Bridge log"
                header: Item { height: 8 }
                footer: Item { height: 8 }
                delegate: Text {
                    required property var modelData
                    width: view.width - 24
                    x: 12
                    text: modelData.text
                    font.family: monoFont
                    font.pixelSize: 12
                    color: modelData.problem ? Theme.critical : Theme.text
                    wrapMode: Text.WrapAnywhere
                    textFormat: Text.PlainText
                    lineHeight: 1.15
                }
            }

            Text {
                visible: page.lines.length === 0
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.margins: 16
                text: app.log.length === 0 ? "No log yet. It starts when the bridge starts." : "No lines match."
                font.family: uiFont
                font.pixelSize: Theme.body
                color: Theme.textSecondary
            }
        }

        Text {
            text: app.logPath
            font.family: uiFont
            font.pixelSize: Theme.caption
            color: Theme.textTertiary
        }
    }
}
