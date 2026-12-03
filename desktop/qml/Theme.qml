pragma Singleton
import QtQuick

// Windows 11 (WinUI 3) color and type tokens, light and dark.
QtObject {
    readonly property bool dark: Application.styleHints.colorScheme === Qt.Dark

    // Surfaces
    readonly property color window: dark ? "#202020" : "#f3f3f3"
    readonly property color card: dark ? "#2b2b2b" : "#fbfbfb"
    readonly property color cardHover: dark ? "#323232" : "#f6f6f6"
    readonly property color cardStroke: dark ? "#1c1c1c" : "#e5e5e5"
    readonly property color divider: dark ? "#3a3a3a" : "#e5e5e5"
    readonly property color subtleHover: dark ? Qt.rgba(1, 1, 1, 0.0605) : Qt.rgba(0, 0, 0, 0.0373)
    readonly property color subtlePressed: dark ? Qt.rgba(1, 1, 1, 0.0419) : Qt.rgba(0, 0, 0, 0.0241)
    readonly property color subtleSelected: dark ? Qt.rgba(1, 1, 1, 0.0605) : Qt.rgba(0, 0, 0, 0.0373)
    readonly property color codeBackground: dark ? "#1c1c1c" : "#ffffff"

    // Text
    readonly property color text: dark ? "#ffffff" : "#1b1b1b"
    readonly property color textSecondary: dark ? "#c8c8c8" : "#5c5c5c"
    readonly property color textTertiary: dark ? "#9a9a9a" : "#707070"
    readonly property color textDisabled: dark ? "#787878" : "#a0a0a0"

    // One accent: the icon's teal
    readonly property color accent: dark ? "#4cc2c4" : "#0e6e73"
    readonly property color accentText: dark ? "#6fd3d4" : "#0b5d61"

    // State (always paired with text)
    readonly property color success: dark ? "#6ccb5f" : "#0f7b0f"
    readonly property color caution: dark ? "#fce100" : "#9d5d00"
    readonly property color critical: dark ? "#ff99a4" : "#c42b1c"
    readonly property color neutral: dark ? "#9a9a9a" : "#8a8a8a"
    readonly property color successBackground: dark ? "#393d1b" : "#dff6dd"
    readonly property color cautionBackground: dark ? "#433519" : "#fff4ce"
    readonly property color criticalBackground: dark ? "#442726" : "#fde7e9"
    readonly property color infoBackground: dark ? "#2b2b2b" : "#f6f6f6"

    // Type ramp (WinUI): caption 12, body 14, subtitle 20, title 28
    readonly property int caption: 12
    readonly property int body: 14
    readonly property int subtitle: 20
    readonly property int title: 28

    // Segoe Fluent Icons / Segoe MDL2 Assets code points
    readonly property string iconHome: ""
    readonly property string iconContext: ""
    readonly property string iconSettings: ""
    readonly property string iconLog: ""
    readonly property string iconCalculator: ""
    readonly property string iconChat: ""
    readonly property string iconBridge: ""
    readonly property string iconModel: ""
    readonly property string iconReasoning: ""
    readonly property string iconInstructions: ""
    readonly property string iconWeb: ""
    readonly property string iconAwake: ""
    readonly property string iconStart: ""
    readonly property string iconAccount: ""
    // Windows 10's MDL2 font draws E8B7 as a page; F12B is its folder.
    readonly property string iconFolder: iconFont === "Segoe MDL2 Assets" ? "" : ""
    readonly property string iconContextPack: ""
    readonly property string iconOpen: ""
    readonly property string iconAdd: ""
    readonly property string iconDelete: ""
    readonly property string iconCopy: ""
    readonly property string iconInfo: ""
    readonly property string iconWarning: ""
    readonly property string iconError: ""
    readonly property string iconSuccess: ""
    readonly property string iconClose: ""
    readonly property string iconMore: ""
    readonly property string iconFilter: ""
    readonly property string iconDocument: ""
    readonly property string iconChevron: ""
    readonly property string iconRefresh: ""
}
