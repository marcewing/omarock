import QtQuick

// A cover filling its box, cropped to it, and decoded at no more than reach
// times the box. An Image that crops (PreserveAspectCrop) with a sourceSize
// has Qt decode the image at the size that covers sourceSize, so a thin one
// grows: 4096 by 1 in an 88-pixel box decodes at 720,896 by 176, half a
// gigabyte, on the thread the bar and every plugin share. Stretched instead,
// sourceSize is a bound Qt only ever shrinks an image to, keeping its shape,
// and this item crops what it decoded. An image too thin to keep a pixel
// across within the bound decodes empty, and isn't shown (failed).
Item {
  id: root

  property string source: ""
  property real reach: 2
  property bool mipmap: false
  readonly property alias status: image.status
  readonly property bool shown: image.status === Image.Ready && image.implicitWidth > 0 && image.implicitHeight > 0
  readonly property bool failed: image.status === Image.Error || (image.status === Image.Ready && !root.shown)

  clip: true

  Image {
    id: image
    readonly property real fill: implicitWidth > 0 && implicitHeight > 0
      ? Math.max(root.width / implicitWidth, root.height / implicitHeight) : 0
    width: implicitWidth * fill
    height: implicitHeight * fill
    x: (root.width - width) / 2
    y: (root.height - height) / 2
    // Not before the box has its size, so nothing is decoded whole first.
    source: root.width > 0 && root.height > 0 ? root.source : ""
    sourceSize.width: Math.ceil(root.width * root.reach)
    sourceSize.height: Math.ceil(root.height * root.reach)
    fillMode: Image.Stretch
    asynchronous: true
    cache: true
    smooth: true
    mipmap: root.mipmap
    visible: root.shown
  }
}
