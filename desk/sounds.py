"""Interface sounds with a volume control."""
from PySide6.QtCore import QObject, QUrl
from PySide6.QtMultimedia import QSoundEffect

from core.resource_manager import ResourceManager

# name: (title, when it plays, pad colour)
SOUNDS = {
    "order": ("单号已识别", "接着扫 SKU", "#C4B3FF"),
    "pass": ("放行", "SKU 正确", "#7FD9AE"),
    "block": ("拦截", "SKU 不对，停下", "#FF8C93"),
    "hold": ("提醒", "任务停止或需要确认", "#FFB224"),
    "file": ("文件已放入", "识别成功", "#9CCBFA"),
    "done": ("任务完成", "压缩或生成结束", "#FFD338"),
}
ALARM_FLOOR = 35


def effective_volume(name, settings):
    """Volume 0-100 for a sound, after the user's sound settings."""
    volume = max(0, min(100, int(settings.get("volume", 60))))
    if name == "click" and not settings.get("click_sound", False):
        return 0
    if name == "block" and settings.get("alarm_when_muted", True):
        return max(volume, ALARM_FLOOR)
    return volume


class SoundBoard(QObject):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.effects = {}
        for name in [*SOUNDS, "click"]:
            effect = QSoundEffect(self)
            effect.setSource(QUrl.fromLocalFile(str(ResourceManager().asset("sounds", "desk", f"{name}.wav"))))
            self.effects[name] = effect

    def play(self, name):
        volume = effective_volume(name, self.settings)
        if volume:
            for other in self.effects.values():
                other.stop()  # one clear answer per scan, never two at once
            self.effects[name].setVolume(volume / 100)
            self.effects[name].play()
