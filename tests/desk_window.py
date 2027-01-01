"""Shared helper: close a DeskWindow and free it, so its sound effects do not pile up."""
import shiboken6


def dispose(window):
    window.close()
    if shiboken6.isValid(window):
        shiboken6.delete(window)
