import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "."

ScrollView {
    id: page
    property bool active: false
    contentWidth: availableWidth
    clip: true
    readonly property var s: app.state
    readonly property bool bridgeOff: s.bridge === "stopped"
    onActiveChanged: if (active && app.models.length === 0) app.loadModels()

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
            message: s.pageMayBeOpen ? "Close NspireAI on the calculator first (Esc)." : ""
            action: Button {
                text: "Restart"
                enabled: !s.pageMayBeOpen && s.busy === ""
                onClicked: app.restart()
            }
        }

        SectionLabel { text: "ChatGPT"; Layout.topMargin: 0 }

        SettingsCard {
            glyph: Theme.iconAccount
            title: s.signedIn && s.planUsage ? "Using ChatGPT plan" : "Use your ChatGPT plan"
            description: s.signedIn ? (s.planUsage ? s.email : "ChatGPT plan use isn't enabled")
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
                visible: s.signedIn
                text: "Sign out"
                enabled: !s.signingIn
                onClicked: app.signOut()
            }
        }

        SettingsCard {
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
