import QtQuick
import QtQuick.Layouts

Text {
    Layout.topMargin: 20
    Layout.bottomMargin: 4
    font.family: uiFont
    font.pixelSize: Theme.body
    font.weight: Font.DemiBold
    color: Theme.text
    Accessible.role: Accessible.Heading
}
