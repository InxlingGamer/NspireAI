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
    onActiveChanged: if (active) app.refreshCourses()

    property string addFilesTo: ""

    ColumnLayout {
        width: Math.min(page.availableWidth - 72, 1000)
        x: 36
        spacing: 4

        Text {
            Layout.fillWidth: true
            text: "A course chat sends the course's text with every question, so answers follow your lectures. "
                  + "On the calculator: cat, then c, then pick the course."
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
                text: "Add course…"
                highlighted: true
                onClicked: newCourse.open()
            }
            Button {
                text: "Open courses folder"
                onClicked: app.openCoursesFolder()
            }
        }

        // Empty state: left-aligned, says what to do.
        Rectangle {
            visible: app.courses.length === 0 && app.state.busy !== "courses"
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
                    text: "No courses yet"
                    font.family: uiFont
                    font.pixelSize: Theme.body
                    font.weight: Font.DemiBold
                    color: Theme.text
                }
                Text {
                    Layout.fillWidth: true
                    text: "Add a course and choose its lecture PDFs, notes or cheat sheets (PDF, txt or md)."
                    font.family: uiFont
                    font.pixelSize: Theme.body
                    color: Theme.textSecondary
                    wrapMode: Text.Wrap
                }
            }
        }

        Repeater {
            model: app.courses
            delegate: SettingsCard {
                required property var modelData
                glyph: Theme.iconCourse
                title: modelData.name
                description: modelData.files.length === 0 ? "No files yet: add PDFs, txt or md files"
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
                            onTriggered: { removeDialog.course = modelData.name; removeDialog.open() }
                        }
                    }
                }
            }
        }

        Text {
            Layout.topMargin: 12
            Layout.fillWidth: true
            visible: app.courses.length > 0
            text: "Courses live in " + app.dataPath + "\\context. Changes show on the calculator the next time you open its course list."
            font.family: uiFont
            font.pixelSize: Theme.caption
            color: Theme.textTertiary
            wrapMode: Text.Wrap
        }
        Item { implicitHeight: 24 }
    }

    FileDialog {
        id: filePicker
        title: page.addFilesTo ? "Add files to " + page.addFilesTo : "Choose course files"
        fileMode: FileDialog.OpenFiles
        nameFilters: ["Course files (*.pdf *.txt *.md)"]
        onAccepted: {
            if (page.addFilesTo) app.addFiles(page.addFilesTo, selectedFiles)
            else newCourse.files = selectedFiles
        }
    }

    Dialog {
        id: newCourse
        property var files: []
        title: "New course"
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
                placeholderText: "e.g. Physics"
                Accessible.name: "Course name"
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
                    text: newCourse.files.length === 0 ? "No files chosen (you can add them later)"
                        : newCourse.files.length + (newCourse.files.length === 1 ? " file chosen" : " files chosen")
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
                const problem = app.addCourse(nameField.text, newCourse.files)
                if (problem) error.text = problem
                else newCourse.close()
            }
            onRejected: newCourse.close()
        }
    }

    Dialog {
        id: removeDialog
        property string course
        title: "Remove " + course + "?"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 440
        Label {
            width: parent.width
            text: "The folder and its files go to the Recycle Bin. Chats on the calculator that use this course keep their messages but no longer get its text."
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
            onAccepted: { app.removeCourse(removeDialog.course); removeDialog.close() }
            onRejected: removeDialog.close()
        }
    }
}
