"""Stop Report 持久化层共享错误类型。"""


class HostStopReportError(ValueError):
    """Stop Report 历史不可安全读取。"""


class HostStopReportIndexError(HostStopReportError):
    """Stop Report 索引或迁移状态不可安全使用。"""
