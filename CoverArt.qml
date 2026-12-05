import QtQuick
import qs.Commons
import qs.Commons as Commons
import "ArtStore.js" as Store

// Album cover, or a quiet music-note tile when the album has none (common
// until beets has fetched it, and for compilations and bootlegs), and while a
// remote one is fetched, or when it's refused.
Item {
  id: root

  property string source: ""
  // The panel's ArtCache: a remote cover shows only as the file it made.
  property var art: null
  property color foreground: Commons.Color.foreground
  property string fontFamily: Style.font.family

  readonly property string shown: root.art ? root.art.local(root.source) : Store.isOwn(root.source) ? root.source : ""
  readonly property bool showingImage: image.shown && root.shown !== ""

  Rectangle {
    anchors.fill: parent
    visible: !root.showingImage
    radius: Style.cornerRadius
    color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.06)
    border.width: 1
    border.color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.14)

    Text {
      textFormat: Text.PlainText
      anchors.centerIn: parent
      text: "󰝚"
      color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.35)
      font.family: root.fontFamily
      font.pixelSize: Math.round(Math.min(parent.width, parent.height) * 0.4)
    }
  }

  // Decoded at no more than twice the box, whatever the cover's shape.
  CoverImage {
    id: image
    anchors.fill: parent
    source: root.shown
    mipmap: true
    visible: root.showingImage
  }
}
