import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "."

ScrollView {
    id: page
    property bool active: false
    contentWidth: availableWidth
    clip: true
    onActiveChanged: if (active && !screenshotMode) app.refreshContextPacks()

    property string addFilesTo: ""

    ColumnLayout {
        width: Math.min(page.availableWidth - 72, 1000)
        x: 36
        spacing: 4

        Text {
            Layout.fillWidth: true
            text: "A context pack is a folder of your files (PDF, text, Markdown). Its text is sent with every "
                  + "question in a chat started with it on the calculator: cat, then c, then pick the pack."
            font.family: uiFont
            font.pixelSize: Theme.body
            color: Theme.textSecondary
            wrapMode: Text.Wrap
        }

        RowLayout {
            Layout.topMargin: 12
            Layout.bottomMargin: 8
            spacing: 8
            Button {
                text: "Add context pack…"
                highlighted: true
                onClicked: newPack.open()
            }
            Button {
                text: "Open context packs folder"
                onClicked: app.openContextFolder()
            }
        }

        // Empty state: left-aligned, says what to do.
        Rectangle {
            visible: app.contextPacks.length === 0 && app.state.busy !== "context"
            Layout.fillWidth: true
            implicitHeight: emptyColumn.implicitHeight + 40
            radius: 4
            color: Theme.card
            border.color: Theme.cardStroke
            ColumnLayout {
                id: emptyColumn
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 20
                spacing: 4
                Text {
                    text: "No context packs yet"
                    font.family: uiFont
                    font.pixelSize: Theme.body
                    font.weight: Font.DemiBold
                    color: Theme.text
                }
                Text {
                    Layout.fillWidth: true
                    text: "Add a context pack and choose your notes, documents or references (PDF, text or Markdown)."
                    font.family: uiFont
                    font.pixelSize: Theme.body
                    color: Theme.textSecondary
                    wrapMode: Text.Wrap
                }
            }
        }

        Repeater {
            model: app.contextPacks
            delegate: SettingsCard {
                required property var modelData
                glyph: Theme.iconContextPack
                title: modelData.name
                description: modelData.files.length === 0
                    ? (modelData.cut ? "No reference text is sent (context cache size limit)."
                                     : "No files yet: add PDFs, txt or md files")
                    : modelData.files.length + (modelData.files.length === 1 ? " file" : " files")
                      + ", about " + Math.max(1, Math.round(modelData.tokens / 1000)) + "k tokens per question"
                      + (modelData.cut ? ". Only the first part is sent (size limit)." : "")
                descriptionColor: modelData.cut || modelData.files.length === 0 ? Theme.caution : Theme.textSecondary
                Button {
                    text: "Add files…"
                    onClicked: { page.addFilesTo = modelData.name; filePicker.open() }
                }
                Button {
                    text: "Open folder"
                    onClicked: app.openFolder(modelData.path)
                }
                ToolButton {
                    implicitWidth: 36
                    contentItem: Glyph { glyph: Theme.iconMore }
                    Accessible.name: "More actions for " + modelData.name
                    ToolTip.visible: hovered
                    ToolTip.text: "More"
                    onClicked: moreMenu.open()
                    Menu {
                        id: moreMenu
                        y: parent.height
                        MenuItem {
                            text: "Remove…"
                            onTriggered: { removeDialog.packName = modelData.name; removeDialog.open() }
                        }
                    }
                }
            }
        }

        Text {
            Layout.topMargin: 12
            Layout.fillWidth: true
            visible: app.contextPacks.length > 0
            text: "Context packs live in " + app.dataPath + "\\context. Changes show on the calculator the next time you open its context pack list."
            font.family: uiFont
            font.pixelSize: Theme.caption
            color: Theme.textTertiary
            wrapMode: Text.Wrap
        }
        Item { implicitHeight: 24 }
    }

    FileDialog {
        id: filePicker
        title: page.addFilesTo ? "Add files to " + page.addFilesTo : "Choose context pack files"
        fileMode: FileDialog.OpenFiles
        nameFilters: ["Context pack files (*.pdf *.txt *.md)"]
        onAccepted: {
            if (page.addFilesTo) app.addFiles(page.addFilesTo, selectedFiles)
            else newPack.files = selectedFiles
        }
    }

    Dialog {
        id: newPack
        property var files: []
        title: "New context pack"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 440
        standardButtons: Dialog.Cancel
        onOpened: { nameField.text = ""; files = []; error.text = ""; nameField.forceActiveFocus() }

        ColumnLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            spacing: 8
            Label { text: "Name (shown on the calculator)" }
            TextField {
                id: nameField
                Layout.fillWidth: true
                placeholderText: "e.g. Physics notes"
                Accessible.name: "Context pack name"
                onTextChanged: error.text = ""
            }
            RowLayout {
                Layout.topMargin: 8
                spacing: 12
                Button {
                    text: "Choose files…"
                    onClicked: { page.addFilesTo = ""; filePicker.open() }
                }
                Label {
                    Layout.fillWidth: true
                    text: newPack.files.length === 0 ? "No files chosen (you can add them later)"
                        : newPack.files.length + (newPack.files.length === 1 ? " file chosen" : " files chosen")
                    color: Theme.textSecondary
                    elide: Text.ElideRight
                }
            }
            Label {
                id: error
                Layout.fillWidth: true
                visible: text !== ""
                color: Theme.critical
                wrapMode: Text.Wrap
            }
        }

        footer: DialogButtonBox {
            Button {
                text: "Create"
                highlighted: true
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            Button {
                text: "Cancel"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
            onAccepted: {
                const problem = app.addContextPack(nameField.text, newPack.files)
                if (problem) error.text = problem
                else newPack.close()
            }
            onRejected: newPack.close()
        }
    }

    Dialog {
        id: removeDialog
        property string packName
        title: "Remove " + packName + "?"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 440
        Label {
            width: parent.width
            text: "The folder and its files go to the Recycle Bin. Chats on the calculator that use this context pack keep their messages but no longer get its text."
            wrapMode: Text.Wrap
        }
        footer: DialogButtonBox {
            Button {
                text: "Remove"
                highlighted: true
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            Button {
                text: "Cancel"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
            onAccepted: { app.removeContextPack(removeDialog.packName); removeDialog.close() }
            onRejected: removeDialog.close()
        }
    }
}
