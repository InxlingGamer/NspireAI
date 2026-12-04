import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

ApplicationWindow {
    id: window
    width: 920
    height: 640
    minimumWidth: 720
    minimumHeight: 520
    visible: !screenshotMode || true
    title: "NspireAI"
    color: Theme.window
    font.family: uiFont
    font.pixelSize: Theme.body

    property int currentPage: 0
    readonly property var pageTitles: ["Home", "Context", "Settings", "Log"]

    function goTo(index) { currentPage = index }

    // ----- notices (InfoBars above the page) -----
    ListModel { id: notices }
    property int noticeSerial: 0
    function clearNotices() { notices.clear() }
    function addNotice(severity, title, message) {
        for (let i = 0; i < notices.count; i++)
            if (notices.get(i).title === title) notices.remove(i)
        noticeSerial += 1
        notices.insert(0, { severity: severity, title: title, message: message, serial: noticeSerial })
        while (notices.count > 3) notices.remove(notices.count - 1)
    }
    Connections {
        target: app
        function onNotice(severity, title, message) { window.addNotice(severity, title, message) }
        function onConfirmInstall(replacePage) {
            installNotice.replacePage = replacePage
            installNotice.open()
        }
        function onStateChanged() {
            if (app.state.planNoticePending && !planNotice.opened) planNotice.open()
            else if (!app.state.planNoticePending && planNotice.opened) planNotice.close()
        }
    }

    Dialog {
        id: installNotice
        objectName: "installNotice"
        anchors.centerIn: Overlay.overlay
        popupType: Popup.Item
        width: Math.min(460, window.width - 48)
        modal: true
        property bool replacePage: false
        title: replacePage ? "Replace NspireAI on the calculator?" : "Copy NspireAI to the calculator?"
        contentItem: Label {
            text: "Close NspireAI on the calculator first.\n\nThe calculator will show \"Document Sent\" while files are checked; press OK there each time."
            wrapMode: Text.Wrap
        }
        footer: DialogButtonBox {
            Button {
                text: installNotice.replacePage ? "Replace" : "Copy"
                highlighted: true
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            Button {
                text: "Cancel"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
            onAccepted: installNotice.accept()
            onRejected: installNotice.reject()
        }
        onAccepted: app.installCalculator(replacePage)
    }

    Dialog {
        id: planNotice
        anchors.centerIn: Overlay.overlay
        popupType: Popup.Item
        enter: Transition {}
        exit: Transition {}
        width: Math.min(460, window.width - 48)
        modal: true
        title: "You're using your ChatGPT plan"
        // Only the user's own close counts as seen (not a state change closing it).
        onClosed: if (app.state.planNoticePending) app.acknowledgePlanNotice()
        contentItem: Label {
            text: "Eligible usage in this app uses your ChatGPT plan. Manage usage in your ChatGPT settings."
            wrapMode: Text.Wrap
        }
        footer: DialogButtonBox {
            Button {
                text: "Got it"
                highlighted: true
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            onAccepted: planNotice.accept()
        }
    }

    Shortcut { sequence: "Ctrl+L"; onActivated: window.goTo(3) }
    Shortcut { sequence: "Ctrl+1"; onActivated: window.goTo(0) }
    Shortcut { sequence: "Ctrl+2"; onActivated: window.goTo(1) }
    Shortcut { sequence: "Ctrl+3"; onActivated: window.goTo(2) }
    Shortcut { sequence: "Ctrl+4"; onActivated: window.goTo(3) }

    onClosing: app.windowClosed()
    onActiveChanged: if (active && !screenshotMode) { app.poll(); if (currentPage === 1) app.refreshContextPacks() }

    RowLayout {
        anchors.fill: parent
        spacing: 0

        // ----- navigation pane -----
        ColumnLayout {
            Layout.preferredWidth: 228
            Layout.fillHeight: true
            Layout.leftMargin: 4
            Layout.topMargin: 8
            Layout.bottomMargin: 8
            spacing: 4

            Repeater {
                model: [
                    { text: "Home", glyph: Theme.iconHome },
                    { text: "Context", glyph: Theme.iconContext },
                    { text: "Settings", glyph: Theme.iconSettings },
                    { text: "Log", glyph: Theme.iconLog }
                ]
                delegate: NavItem {
                    required property var modelData
                    required property int index
                    Layout.fillWidth: true
                    Layout.rightMargin: 4
                    text: modelData.text
                    glyph: modelData.glyph
                    selected: window.currentPage === index
                    onClicked: window.goTo(index)
                }
            }
            Item { Layout.fillHeight: true }

            // Bridge state, always visible (like a status footer in the pane).
            RowLayout {
                Layout.leftMargin: 16
                Layout.rightMargin: 12
                Layout.bottomMargin: 8
                spacing: 8
                StateText {
                    text: "Bridge: " + app.state.bridgeText.toLowerCase()
                    tone: app.state.bridge === "running" ? "success"
                        : app.state.bridge === "stopped" ? "neutral" : "caution"
                }
            }
        }

        // ----- content -----
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.topMargin: 24
            spacing: 0

            PageHeader {
                text: window.pageTitles[window.currentPage]
                Layout.leftMargin: 36
                Layout.rightMargin: 36
            }

            ColumnLayout {
                Layout.leftMargin: 36
                Layout.rightMargin: 36
                Layout.maximumWidth: 1000 + 72
                Layout.fillWidth: true
                Layout.topMargin: notices.count > 0 ? 8 : 0
                spacing: 8
                Repeater {
                    model: notices
                    delegate: InfoBar {
                        id: bar
                        required property int index
                        required property var model
                        readonly property int serial: model.serial
                        Layout.fillWidth: true
                        severity: model.severity
                        title: model.title
                        message: model.message
                        onClosed: notices.remove(index)
                        Timer {
                            running: bar.severity === "success" || bar.severity === "info"
                            interval: 8000
                            onTriggered: {
                                for (let i = 0; i < notices.count; i++)
                                    if (notices.get(i).serial === bar.serial) { notices.remove(i); break }
                            }
                        }
                    }
                }
            }

            InfoBar {
                Layout.fillWidth: true
                Layout.leftMargin: 36
                Layout.rightMargin: 36
                Layout.topMargin: 8
                visible: app.state.calculatorProgress !== ""
                severity: "info"
                closable: false
                title: app.state.calculatorProgress
            }

            StackLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.topMargin: 12
                currentIndex: window.currentPage
                HomePage {
                    onOpenPage: (index) => window.goTo(index)
                    onOpenAdvanced: {
                        window.goTo(2)
                        Qt.callLater(() => settingsPage.scrollToAdvanced(true))
                    }
                }
                ContextPage { active: window.currentPage === 1 }
                SettingsPage {
                    id: settingsPage
                    active: window.currentPage === 2
                    onSetupRequested: window.goTo(0)
                }
                LogPage { active: window.currentPage === 3 }
            }
        }
    }
}
