"""Log-record queries shared by the failure-handling tests."""


def records_carrying(caplog, error: BaseException) -> list:
    """Records logged with ``error`` as their exception, i.e. with its traceback."""
    return [r for r in caplog.records if r.exc_info and r.exc_info[1] is error]
