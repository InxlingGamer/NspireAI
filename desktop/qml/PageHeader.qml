import QtQuick
import QtQuick.Layouts

Text {
    Layout.bottomMargin: 8
    font.family: uiFont === "Segoe UI" ? "Segoe UI" : "Segoe UI Variable Display"
    font.pixelSize: Theme.title
    font.weight: Font.DemiBold
    color: Theme.text
    Accessible.role: Accessible.Heading
}
