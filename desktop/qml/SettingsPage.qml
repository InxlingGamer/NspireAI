import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

ScrollView {
    id: page
    objectName: "settingsPage"
    signal setupRequested()
    property bool active: false
    contentWidth: availableWidth
    clip: true
    readonly property var s: app.state
    readonly property bool bridgeOff: s.bridge === "stopped"
    onActiveChanged: if (active && !screenshotMode && app.models.length === 0) app.loadModels()
    function scrollToAdvanced(show) {
        contentItem.contentY = show ? Math.min(advanced.y, Math.max(0, contentHeight - availableHeight)) : 0
    }

    ColumnLayout {
        width: Math.min(page.availableWidth - 72, 1000)
        x: 36
        spacing: 4

        InfoBar {
            visible: s.restartPending
            closable: false
            Layout.bottomMargin: 12
            severity: "info"
            title: "Restart the bridge to use your new settings"
            message: s.useApiKey && !s.apiKeySaved ? "Save an OpenAI API key below."
                   : s.pageMayBeOpen ? "Close NspireAI on the calculator first (Esc)." : ""
            action: Button {
                text: "Restart"
                enabled: !s.pageMayBeOpen && s.busy === "" && (!s.useApiKey || s.apiKeySaved)
                onClicked: app.restart()
            }
        }

        SectionLabel { visible: !s.useApiKey; text: "ChatGPT"; Layout.topMargin: 0 }

        SettingsCard {
            visible: !s.useApiKey
            glyph: Theme.iconAccount
            title: s.signedIn && s.planUsage ? "Using ChatGPT plan" : "Use your ChatGPT plan"
            description: s.signedIn ? (s.planUsage ? s.email : "ChatGPT plan use isn't enabled")
                                    : s.canForgetAccount && s.chatError ? "The saved account could not be read. Forget it to sign in again."
                                    : s.canForgetAccount ? "Sign in again or forget the saved account."
                                    : "Use your ChatGPT plan to answer questions from the calculator."
            Button {
                visible: !s.signedIn || !s.planUsage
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
            Button {
                visible: s.signedIn || s.canForgetAccount
                text: s.signedIn ? "Sign out" : "Forget account"
                enabled: !s.signingIn
                onClicked: app.signOut()
            }
        }

        SettingsCard {
            visible: !s.useApiKey
            glyph: Theme.iconModel
            title: "Model"
            description: "Default is the first model your plan lists."
            ComboBox {
                id: modelBox
                Layout.preferredWidth: 240
                Accessible.name: "Model"
                textRole: "name"
                valueRole: "slug"
                model: {
                    const items = [{ name: app.models.length ? "Default (" + app.models[0].slug + ")" : "Default", slug: "" }]
                    let found = s.model === ""
                    for (const m of app.models) {
                        items.push({ name: m.slug, slug: m.slug })
                        if (m.slug === s.model) found = true
                    }
                    if (!found) items.push({ name: s.model, slug: s.model })
                    return items
                }
                currentIndex: Math.max(0, indexOfValue(s.model))
                onActivated: app.setEnv("CHATGPT_MODEL", currentValue)
            }
        }

        SettingsCard {
            visible: !s.useApiKey
            glyph: Theme.iconReasoning
            title: "Reasoning"
            description: "How long the model thinks before it answers. High is slower and more careful."
            ComboBox {
                Layout.preferredWidth: 220
                Accessible.name: "Reasoning"
                textRole: "name"
                valueRole: "value"
                model: [{ name: "High (default)", value: "high" }, { name: "Low", value: "low" }, { name: "Off", value: "off" }]
                currentIndex: Math.max(0, indexOfValue(s.reasoning))
                onActivated: app.setEnv("CHATGPT_REASONING", currentValue === "high" ? "" : currentValue)
            }
        }

        SettingsCard {
            glyph: Theme.iconWeb
            title: "Web search"
            description: page.bridgeOff ? "Lets the model look things up on the web."
                                        : "While the bridge runs, change this on the calculator (menu, 7)."
            Text {
                text: web.checked ? "On" : "Off"
                font.family: uiFont
                font.pixelSize: Theme.body
                color: page.bridgeOff ? Theme.text : Theme.textDisabled
            }
            Switch {
                id: web
                checked: s.web
                enabled: page.bridgeOff
                Accessible.name: "Web search"
                onToggled: app.setWeb(checked)
            }
        }

        SettingsCard {
            glyph: Theme.iconInstructions
            glyphAtTop: true
            title: "Extra instructions for the model"
            description: "Added to NspireAI's built-in instructions, e.g. how you like answers or how you type. Applies to new questions after the bridge restarts."
            extra: ColumnLayout {
                Layout.fillWidth: true
                Layout.topMargin: 8
                ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 112
                    TextArea {
                        id: extraInstructions
                        text: s.extraPrompt
                        wrapMode: TextEdit.Wrap
                        selectByMouse: true
                        Accessible.name: "Extra instructions for the model"
                    }
                }
                Button {
                    text: "Save"
                    enabled: extraInstructions.text !== s.extraPrompt
                    onClicked: app.setEnv("NSPIREAI_EXTRA_PROMPT", extraInstructions.text)
                }
            }
        }

        SectionLabel { text: "Bridge" }

        SettingsCard {
            glyph: Theme.iconStart
            title: "Start the bridge when NspireAI opens"
            description: "Saves a click when you open NspireAI to use the calculator."
            Text {
                text: autoStart.checked ? "On" : "Off"
                font.family: uiFont
                font.pixelSize: Theme.body
                color: Theme.text
            }
            Switch {
                id: autoStart
                checked: s.autoStart
                Accessible.name: "Start the bridge when NspireAI opens"
                onToggled: app.setAutoStart(checked)
            }
        }

        SettingsCard {
            glyph: Theme.iconAwake
            title: "Keep this PC awake"
            description: "While NspireAI is open on the calculator. Sleep cuts the USB connection."
            ComboBox {
                Layout.preferredWidth: 220
                Accessible.name: "Keep this PC awake"
                textRole: "name"
                valueRole: "value"
                model: [{ name: "PC and screen (default)", value: "display" }, { name: "PC only", value: "system" }, { name: "Off", value: "off" }]
                currentIndex: Math.max(0, indexOfValue(s.keepAwake))
                onActivated: app.setEnv("NSPIREAI_KEEP_AWAKE", currentValue === "display" ? "" : currentValue)
            }
        }

        Text {
            Layout.topMargin: 4
            text: "Model, reasoning and keep-awake apply when the bridge starts."
            font.family: uiFont
            font.pixelSize: Theme.caption
            color: Theme.textTertiary
        }

        SettingsCard {
            glyph: Theme.iconFolder
            title: "Data folder"
            description: app.dataPath
            Button {
                text: "Open"
                onClicked: app.openFolder("")
            }
        }

        SectionLabel { text: "Calculator" }

        SettingsCard {
            glyph: Theme.iconCalculator
            title: "Calculator setup"
            extra: RowLayout {
                Layout.topMargin: 6
                Button {
                    text: "Show setup checklist"
                    flat: true
                    onClicked: {
                        app.showSetupChecklist()
                        page.setupRequested()
                    }
                }
                Button {
                    text: "Install on calculator"
                    enabled: s.busy === ""
                    onClicked: app.requestInstall()
                }
            }
        }

        SectionLabel { id: advanced; text: "Advanced" }

        SettingsCard {
            glyph: Theme.iconAccount
            title: "Use an OpenAI API key instead of ChatGPT sign-in"
            wrapTitle: true
            description: "OpenAI bills API use separately."
            Switch {
                checked: s.useApiKey
                enabled: s.busy === ""
                Accessible.name: "Use an OpenAI API key instead of ChatGPT sign-in"
                onToggled: app.setApiMode(checked)
            }
        }

        SettingsCard {
            visible: s.useApiKey || s.apiKeySaved
            glyph: Theme.iconAccount
            title: "OpenAI API key"
            description: s.apiKeySaved ? "Key saved" : "No key saved"
            extra: RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 6
                TextField {
                    id: apiKey
                    objectName: "apiKeyInput"
                    Layout.fillWidth: true
                    echoMode: TextInput.Password
                    inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
                    placeholderText: "Enter API key"
                    Accessible.name: "OpenAI API key"
                    onEditingFinished: if (!page.active) clear()
                }
                Button {
                    text: "Save"
                    enabled: apiKey.text.length > 0 && s.busy === ""
                    onClicked: {
                        app.saveApiKey(apiKey.text)
                        apiKey.clear()
                    }
                }
                Button {
                    text: "Remove"
                    enabled: s.apiKeySaved && s.busy === ""
                    onClicked: {
                        apiKey.clear()
                        app.removeApiKey()
                    }
                }
            }
        }

        SettingsCard {
            visible: s.useApiKey
            glyph: Theme.iconModel
            title: "OpenAI model"
            description: "Default is " + s.defaultApiModel + ". Enter a model your API key can use."
            extra: RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 6
                TextField {
                    id: apiModel
                    Layout.fillWidth: true
                    text: s.apiModel
                    Accessible.name: "OpenAI model"
                }
                Button {
                    text: "Save"
                    enabled: apiModel.text !== s.apiModel && s.busy === ""
                    onClicked: app.setApiModel(apiModel.text)
                }
            }
        }

        SectionLabel { text: "About" }

        SettingsCard {
            glyph: Theme.iconInfo
            title: "NspireAI " + app.version.version
            description: "Free software under GPL-3.0. Not affiliated with Texas Instruments or OpenAI."
            Button {
                text: "Licenses"
                onClicked: app.openLicenses()
            }
            Button {
                text: "Source code"
                onClicked: app.openSource()
            }
        }
        Item { implicitHeight: 24 }
    }
}
