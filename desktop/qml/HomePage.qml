import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

ScrollView {
    id: page
    signal openPage(int index)
    signal openAdvanced()
    contentWidth: availableWidth
    clip: true

    readonly property var s: app.state
    readonly property bool running: s.bridge === "running"
    readonly property bool stopped: s.bridge === "stopped"
    readonly property bool apiActive: running && s.backend === "openai"
    readonly property bool showApi: s.useApiKey || apiActive

    readonly property string headline: !s.tiFound && stopped ? "TI-Nspire Student Software is missing"
        : stopped ? "The bridge is stopped"
        : s.bridge === "starting" ? "Starting the bridge…"
        : s.bridge === "waiting" ? "Waiting for the calculator"
        : s.helperState === "restarting" ? "Reconnecting to the calculator…"
        : s.pageState === "open" ? "NspireAI is open on the calculator"
        : s.pageState === "silent" ? "The calculator is not answering"
        : "Ready for the calculator"
    readonly property string nextStep: !s.tiFound && stopped
          ? "Install TI-Nspire Student Software, open it once, close it, then start the bridge."
        : stopped ? "Start the bridge, then open nspire_ai on the calculator."
        : s.bridge === "starting" ? "This takes a few seconds."
        : s.bridge === "waiting" ? "Plug the calculator into this PC with its USB cable."
        : s.helperState === "restarting" ? "The connection to the calculator is restarting. This takes about 10 seconds."
        : s.pageState === "open" ? "Ask away on the calculator. Press Esc there before you stop the bridge."
        : s.pageState === "silent" ? "It may be closing or unplugged. Check the cable."
        : s.showPageHint ? ""
        : "Open nspire_ai on the calculator (My Documents)."

    readonly property string calculatorText: stopped ? "Bridge stopped"
        : s.bridge === "starting" ? "Not connected yet"
        : s.bridge === "waiting" ? "Not detected"
        : s.helperState === "restarting" ? "Reconnecting"
        : s.calculatorConnected === false ? "Not connected"
        : s.pageState === "open" ? "NspireAI open"
        : s.pageState === "silent" ? "Not heard from"
        : s.pageState === "closed" ? "Connected, NspireAI closed"
        : "Connected, NspireAI not opened"
    readonly property string calculatorTone: stopped || s.bridge === "starting" ? "neutral"
        : s.bridge === "waiting" || s.helperState === "restarting" || s.pageState === "silent" ? "caution"
        : s.pageState === "open" ? "success" : "neutral"

    ColumnLayout {
        width: Math.min(page.availableWidth - 72, 1000)
        x: 36
        spacing: 4

        SetupChecklist { id: checklist }

        InfoBar {
            visible: !s.useApiKey && typeof s.chatgptUsageLimitAt === "number" && s.bridge === "running"
            Layout.bottomMargin: 8
            closable: false
            severity: "warning"
            title: "Usage limit reached"
            message: "Review your plan or this app's limit in ChatGPT settings."
            action: Button {
                text: "Manage usage"
                highlighted: true
                onClicked: Qt.openUrlExternally("https://chatgpt.com/settings/usage")
            }
        }

        InfoBar {
            visible: s.showPageHint
            Layout.bottomMargin: 8
            closable: false
            severity: "info"
            title: "Open NspireAI on the calculator: Home → My Documents → nspire_ai."
            message: "If it won't start, stop the bridge and use Check calculator."
        }

        // ----- hero: state, next step, the one primary action -----
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: hero.implicitHeight + 40
            radius: 8
            color: Theme.card
            border.color: Theme.cardStroke

            RowLayout {
                id: hero
                anchors.fill: parent
                anchors.margins: 20
                spacing: 20

                Image {
                    source: appIcon
                    sourceSize: Qt.size(128, 128)
                    Layout.preferredWidth: 64
                    Layout.preferredHeight: 64
                    smooth: true
                    mipmap: true
                    Accessible.ignored: true
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    Text {
                        text: page.headline
                        Layout.fillWidth: true
                        font.family: uiFont === "Segoe UI" ? "Segoe UI" : "Segoe UI Variable Display"
                        font.pixelSize: Theme.subtitle
                        font.weight: Font.DemiBold
                        color: Theme.text
                        wrapMode: Text.Wrap
                        Accessible.role: Accessible.Heading
                    }
                    Text {
                        text: page.nextStep
                        visible: text !== ""
                        Layout.fillWidth: true
                        font.family: uiFont
                        font.pixelSize: Theme.body
                        color: Theme.textSecondary
                        wrapMode: Text.Wrap
                    }
                }

                ColumnLayout {
                    spacing: 8
                    Layout.alignment: Qt.AlignVCenter
                    Button {
                        id: primary
                        Layout.preferredWidth: 140
                        focus: true
                        highlighted: page.stopped
                        text: s.busy === "start" || s.bridge === "starting" ? "Starting…"
                            : s.busy === "stop" || s.busy === "quit" ? "Stopping…"
                            : page.stopped ? "Start"
                            : s.bridge === "waiting" ? "Cancel" : "Stop"
                        enabled: s.busy === "" && s.bridge !== "starting" && !s.pageMayBeOpen
                                 && (!page.stopped || (s.tiFound && (!s.useApiKey || s.apiKeySaved)))
                        Accessible.name: page.stopped ? "Start the bridge" : s.bridge === "waiting" ? "Cancel starting the bridge" : "Stop the bridge"
                        onClicked: page.stopped ? app.start() : app.stop()
                        Keys.onReturnPressed: if (enabled) clicked()
                    }
                    Button {
                        Layout.preferredWidth: 140
                        text: "Open log"
                        flat: true
                        onClicked: app.openLog()
                    }
                }
            }
        }

        InfoBar {
            visible: s.pageMayBeOpen
            Layout.topMargin: 8
            closable: false
            severity: "warning"
            title: "Stop is off while NspireAI is open"
            message: "Press Esc on the calculator to close NspireAI, then stop the bridge."
        }

        InfoBar {
            visible: s.restartPending
            Layout.topMargin: 8
            closable: false
            severity: "info"
            title: "Restart the bridge to use your new settings"
            message: s.useApiKey && !s.apiKeySaved ? "Save an OpenAI API key in Settings first." : ""
            action: Button {
                text: "Restart"
                enabled: !s.pageMayBeOpen && s.busy === "" && (!s.useApiKey || s.apiKeySaved)
                onClicked: app.restart()
            }
        }

        SectionLabel { text: "Status" }

        SettingsCard {
            glyph: Theme.iconCalculator
            title: "Calculator"
            description: s.bridge === "running" && s.helperRestarts > 0
                         ? "Connection restarted " + s.helperRestarts + (s.helperRestarts === 1 ? " time" : " times") + " since the bridge started"
                         : "TI-Nspire CX II over USB"
            StateText { text: page.calculatorText; tone: page.calculatorTone }
            Button {
                visible: !checklist.visible
                enabled: s.busy === ""
                text: "Check calculator"
                onClicked: app.checkCalculator()
            }
            extra: Text {
                Layout.fillWidth: true
                visible: !checklist.visible && !!s.lastCheck.message
                text: s.lastCheck.message || ""
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                font.family: uiFont
                font.pixelSize: Theme.body
                color: s.lastCheck.pendingCopies ? Theme.caution
                    : s.lastCheck.verdict === "supported" ? Theme.success
                    : s.lastCheck.verdict === "unknown" ? Theme.textSecondary : Theme.caution
            }
        }

        SettingsCard {
            visible: page.showApi
            glyph: Theme.iconAccount
            title: "OpenAI API"
            description: !page.apiActive && !s.apiKeySaved ? "Save an OpenAI API key in Settings."
                : page.running && s.backend === "chatgpt" ? "Your saved API key will be used after the bridge restarts."
                : "Using your OpenAI API key (billed by OpenAI per use)"
            Button {
                text: "Settings"
                flat: true
                onClicked: page.openAdvanced()
            }
        }

        SettingsCard {
            visible: !page.showApi
            glyph: Theme.iconChat
            title: "ChatGPT"
            description: s.signingIn ? "Finish signing in in your browser."
                       : s.signedIn ? (s.planUsage ? "Using ChatGPT plan" + (s.email ? " · " + s.email : "") : "ChatGPT plan use isn't enabled")
                       : s.chatError ? "Cannot read the sign-in: " + s.chatError
                       : "Use your ChatGPT plan to answer questions from the calculator."
            StateText {
                visible: !s.signingIn
                text: s.signedIn && s.planUsage ? "Signed in" : "Not signed in"
                tone: s.signedIn && s.planUsage ? "success" : "caution"
            }
            BusyIndicator {
                visible: s.signingIn
                running: visible
                implicitWidth: 24
                implicitHeight: 24
            }
            Button {
                visible: !(s.signedIn && s.planUsage)
                text: s.signingIn ? "Waiting…" : "Continue with ChatGPT"
                enabled: !s.signingIn
                onClicked: app.signIn()
            }
            Button {
                visible: s.signedIn && s.planUsage
                text: "Manage usage"
                flat: true
                onClicked: Qt.openUrlExternally("https://chatgpt.com/settings/usage")
            }
        }

        SettingsCard {
            glyph: Theme.iconModel
            title: "Model"
            description: s.useApiKey ? "" : "Reasoning " + s.reasoning + (s.web ? ", web search on" : ", web search off")
            Text {
                text: s.useApiKey ? s.apiModel : s.model || (app.models.length ? app.models[0].slug : "Default")
                font.family: uiFont
                font.pixelSize: Theme.body
                color: Theme.textSecondary
            }
            Button {
                text: "Change"
                flat: true
                onClicked: s.useApiKey ? page.openAdvanced() : page.openPage(2)
            }
        }

        Item { implicitHeight: 24 }
    }
}
