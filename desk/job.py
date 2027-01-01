"""Run one function away from the interface thread."""
from PySide6.QtCore import QThread, Signal

from modules.label_sort.sorter import SortError
from modules.shelf_fill.filler import FillError


class Job(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, work, parent):
        super().__init__(parent)
        self.work = work

    def run(self):
        try:
            value = self.work()
        except (FillError, SortError) as error:
            self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(f"处理时出错：{error}")
        else:
            self.succeeded.emit(value)


class JobPage:
    """Mixin for pages that run one Job at a time and keep it in self.job."""
    job = None

    @property
    def busy(self):
        return self.job is not None

    def run_job(self, work, on_success, on_failure):
        self.job = Job(work, self)
        outcome = []
        self.job.succeeded.connect(lambda value: outcome.append((on_success, value)))
        self.job.failed.connect(lambda message: outcome.append((on_failure, message)))

        def finish():
            self.job.deleteLater()
            self.job = None
            for handler, value in outcome:
                handler(value)

        self.job.finished.connect(finish)
        self.job.start()
