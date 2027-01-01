"""Draw the app icon (assets/icons/blackcat_desk.ico) from the cat used in the interface."""
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath
from PySide6.QtSvg import QSvgRenderer

from desk import style
from desk.widgets import _HEAD, paint_cat

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
TARGET = ROOT / "assets" / "icons" / "blackcat_desk.ico"
# In the title bar there is no room for pupils, so small icons get plain, larger eyes.
SMALL_EYES = '<ellipse cx="33" cy="49" rx="11" ry="12" fill="#FFE27A"/><ellipse cx="67" cy="49" rx="11" ry="12" fill="#FFE27A"/>'


def draw(size):
    image = QImage(size, size, QImage.Format_RGBA8888)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(0, 0, size, size), size * .22, size * .22)
    painter.fillPath(tile, QColor(style.ZONES["zip"]))
    painter.setClipPath(tile)
    small = size <= 24
    width = size * (.94 if small else .84)
    area = QRectF((size - width) / 2, size * (1.02 if small else 1.0) - width * .88, width, width * .88)
    if small:
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 88">{_HEAD[0]}{SMALL_EYES}</svg>'
        QSvgRenderer(QByteArray(svg.encode())).render(painter, area)
    else:
        paint_cat(painter, area)
    painter.end()
    return Image.frombytes("RGBA", (size, size), bytes(image.constBits()), "raw", "RGBA", image.bytesPerLine())


def main():
    _app = QGuiApplication.instance() or QGuiApplication([])
    images = [draw(size) for size in SIZES]
    images[-1].save(TARGET, sizes=[(size, size) for size in SIZES], append_images=images[:-1])
    print(TARGET)


if __name__ == "__main__":
    main()
