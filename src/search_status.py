"""Machine-readable termination independent of translated search notes."""
from enum import Enum


class Status(str, Enum):
    EXHAUSTED = 'exhausted'
    TARGET = 'target_reached'
    LIMIT = 'page_limit'
    CANCELLED = 'cancelled'
    DUPLICATE = 'duplicate_page'
    PAUSED = 'paused'
    UNKNOWN = 'unknown'
    CONTRADICTION = 'contradiction'

    @property
    def success(self):
        return self in (Status.EXHAUSTED, Status.TARGET, Status.CONTRADICTION)


MESSAGES = {
    Status.EXHAUSTED: '候选分页已取完',
    Status.TARGET: '已达到所需结果数，返回首批命中',
    Status.LIMIT: '达到翻页上限，检索未完成；当前命中数不是全库结果数',
    Status.CANCELLED: '已手动停止，返回部分结果',
    Status.DUPLICATE: '服务器重复返回同一批候选，检索未完成',
    Status.PAUSED: '网络暂时异常，已保留核实结果；可继续检索',
}


class SearchNotes(list):
    """Optional diagnostics sink; existing callers may still pass a plain list."""
    status = Status.UNKNOWN
    missing_fields = ()


def finish(notes, status, missing=(), *, message=None):
    if isinstance(notes, SearchNotes):
        notes.status = status
        notes.missing_fields = tuple(sorted(missing))
    if notes is not None:
        notes.append(message if message is not None else MESSAGES[status])
