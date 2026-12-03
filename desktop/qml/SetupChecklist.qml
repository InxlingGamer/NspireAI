import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

Rectangle {
    id: card
    readonly property var s: app.state
    readonly property bool incomplete: s.setupSteps.some(step => step.state !== "done")
    visible: incomplete || s.forceSetup
    Layout.fillWidth: true
    Layout.bottomMargin: 8
    implicitHeight: content.implicitHeight + 24
    radius: 8
    color: Theme.card
    border.color: Theme.cardStroke

    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: 12
        spacing: 2

        RowLayout {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            Label {
                Layout.fillWidth: true
                text: "Get set up"
                font.family: uiFont
                font.pixelSize: Theme.subtitle
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }
            Button {
                visible: !card.incomplete && card.s.forceSetup
                text: "Hide"
                flat: true
                Accessible.name: "Hide setup checklist"
                onClicked: app.hideSetupChecklist()
            }
        }

        Repeater {
            model: card.s.setupSteps
            delegate: ColumnLayout {
                id: row
                required property var modelData
                required property int index
                Layout.fillWidth: true
                spacing: 0

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Label {
                        Layout.fillWidth: true
                        text: row.modelData.title
                        font.family: uiFont
                        wrapMode: Text.Wrap
                    }
                    StateText {
                        Layout.minimumWidth: implicitWidth
                        text: row.modelData.state === "done" ? "Done"
                            : row.modelData.state === "to do" ? "To do" : "Unknown"
                        tone: row.modelData.state === "done" ? "success"
                            : row.modelData.state === "to do" ? "caution" : "neutral"
                    }
                    Button {
                        text: "How?"
                        flat: true
                        Accessible.name: "How? " + row.modelData.title
                        onClicked: app.openSetupHelp(row.modelData.anchor)
                    }
                }
                Text {
                    Layout.fillWidth: true
                    visible: !!row.modelData.help
                    text: row.modelData.help
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    font.family: uiFont
                    font.pixelSize: Theme.body
                    color: Theme.textSecondary
                }
            }
        }

        Text {
            Layout.fillWidth: true
            Layout.topMargin: 4
            visible: !!card.s.lastCheck.message
            text: card.s.lastCheck.message || ""
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            font.family: uiFont
            font.pixelSize: Theme.body
            color: card.s.lastCheck.pendingCopies ? Theme.caution
                : card.s.lastCheck.verdict === "supported" ? Theme.success
                : card.s.lastCheck.verdict === "unknown" ? Theme.textSecondary : Theme.caution
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 6
            spacing: 6
            Item { Layout.fillWidth: true }
            Button {
                enabled: card.s.busy === ""
                text: "Check calculator"
                Accessible.description: "Reads the calculator's model and OS and looks for Ndless and NspireAI"
                onClicked: app.checkCalculator()
            }
            Button {
                enabled: card.s.busy === ""
                text: "Install on calculator"
                onClicked: app.requestInstall()
            }
        }
    }
}
