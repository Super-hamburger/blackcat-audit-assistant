"""Colours, fonts and the Qt stylesheet."""
from PySide6.QtGui import QFont, QFontDatabase

INK = "#141216"  # the cat's black; never changes with the theme
ZONES = {"paste": "#9CCBFA", "zip": "#FFD338", "print": "#FF9F7D", "scan": "#C4B3FF"}
THEMES = {
    "light": dict(top="#FFFFFF", paper="#FFFFFF", fill="#EDEDF1", text=INK, mute="#5C5965", rule="#DCDBE2",
                  btn=INK, btnt="#FFFFFF", good="#0A774C", bad="#C51F2F"),
    "dark": dict(top="#17161B", paper="#1F1E25", fill="#2E2D37", text="#F2F1F5", mute="#B2AFBD", rule="#403E4B",
                 btn="#FFFFFF", btnt=INK, good="#5AD3A0", bad="#FF8590"),
}
current = dict(THEMES["light"])

QSS = """
QWidget { color: @text; }
QMainWindow, #paper, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget { background: @paper; }
#top { background: @top; }
#fill { background: @fill; }
#zone, #zone QLabel { color: #141216; }
QLabel { background: transparent; }
QLabel[role=mute] { color: @mute; }
QLabel[role=good] { color: @good; }
QLabel[role=bad] { color: @bad; }
#rule { background: @rule; }
#notice { background: @fill; border-left: 6px solid @bad; }
QPushButton { background: @fill; border: none; border-radius: 19px; min-height: 38px; padding: 0 16px; }
QPushButton:hover { background: @rule; }
QPushButton:checked { background: @btn; color: @btnt; font-weight: bold; }
QPushButton#pill { background: transparent; border: 2px solid @text; border-radius: 18px; min-height: 32px; max-height: 32px; font-weight: bold; }
QPushButton#pill:hover, QPushButton#pill:checked { background: @text; color: @paper; }
QPushButton#pill:disabled { color: @mute; border-color: @rule; }
QPushButton#go { background: #141216; color: white; border: 3px solid #141216; border-radius: 29px; min-height: 52px; max-height: 52px; padding: 0 28px; font-size: 17px; font-weight: bold; }
QPushButton#go:hover { background: #38343E; border-color: #38343E; }
#paper QPushButton#go { background: @btn; border-color: @btn; color: @btnt; }
#paper QPushButton#go:disabled { background: @rule; border-color: @rule; color: @mute; }
QPushButton#go:disabled { background: @rule; border-color: @rule; color: @mute; }
#zone QPushButton#go:disabled { background: #C9A52A; border-color: #C9A52A; color: #141216; }
#zone QPushButton#pill { color: #141216; border-color: #141216; }
#zone QPushButton#pill:hover { background: #141216; color: white; }
QPushButton#pill:focus, QPushButton:focus { border: 2px solid @mute; }
QPushButton#go:focus { border-color: white; }
QPushButton#x { background: transparent; min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; border-radius: 14px; padding: 0; font-size: 17px; }
QPushButton#x:disabled { color: @rule; }
QPushButton#x:hover { background: @fill; }
QLineEdit, QSpinBox, QDoubleSpinBox, QDateEdit { background: @paper; border: 2px solid @rule; border-radius: 8px; min-height: 34px; padding: 0 9px; selection-background-color: @btn; selection-color: @btnt; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus { border-color: @text; }
QLineEdit:disabled, QSpinBox:disabled { color: @mute; background: @fill; }
QDateEdit { padding: 0 2px 0 7px; }
QDateEdit::drop-down { border: none; width: 18px; }
QCalendarWidget QAbstractItemView { background: @paper; selection-background-color: @btn; selection-color: @btnt; }
QCalendarWidget QToolButton { background: transparent; padding: 4px 8px; }
QPlainTextEdit { background: @fill; border: none; padding: 10px; }
QTableWidget { background: @paper; border: none; gridline-color: transparent; outline: none; }
QTableWidget::item { border-top: 2px solid @rule; padding: 0 8px; }
QTableWidget::item:selected { background: @fill; color: @text; }
QScrollArea { border: none; }
QScrollBar:vertical { background: transparent; width: 12px; }
QScrollBar::handle:vertical { background: @rule; border-radius: 6px; min-height: 36px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { height: 0; background: none; }
QSlider { min-height: 26px; }
QSlider::groove:horizontal { height: 8px; border-radius: 4px; background: @rule; }
QSlider::sub-page:horizontal { height: 8px; border-radius: 4px; background: @btn; }
QSlider::handle:horizontal { width: 20px; height: 20px; margin: -6px 0; border-radius: 10px; background: @btn; }
QToolTip { background: @btn; color: @btnt; border: none; padding: 5px; }
"""


def stylesheet(theme):
    current.clear()
    current.update(THEMES.get(theme, THEMES["light"]))
    text = QSS
    for key in sorted(current, key=len, reverse=True):
        text = text.replace("@" + key, current[key])
    return text


def text_font(px, bold=False):
    font = QFont()
    font.setFamilies(["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"])
    font.setPixelSize(px)
    font.setBold(bold)
    return font


def number_font(px, condensed=False):
    installed = set(QFontDatabase.families())
    wanted = ["Bahnschrift SemiBold Condensed", "Bahnschrift Condensed"] if condensed else []
    font = QFont()
    font.setFamilies([f for f in wanted if f in installed] + ["Bahnschrift", "Microsoft YaHei UI"])
    font.setPixelSize(px)
    font.setWeight(QFont.Weight.Bold if condensed else QFont.Weight.DemiBold)
    return font
