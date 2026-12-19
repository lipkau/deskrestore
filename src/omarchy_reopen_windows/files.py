"""Opening files that decide what gets launched."""

import os
import stat
from typing import BinaryIO


class UntrustedFileError(Exception):
    """Someone other than the user or root could have written the file."""


def open_trusted(path: str) -> BinaryIO:
    """Open a regular file that only its owner can write, and whose owner is the user or root.

    A symlink is followed, because dotfile managers link configuration into place. The checks are
    made on the file that was opened, so swapping the path afterwards changes nothing.
    """
    # Without O_NONBLOCK a FIFO under this name would block for ever.
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        check_trusted(path, os.fstat(descriptor))
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def check_trusted(path: str, status: os.stat_result) -> None:
    if not stat.S_ISREG(status.st_mode):
        raise UntrustedFileError(f"{path} is not a regular file")
    if status.st_uid not in (0, os.getuid()):
        raise UntrustedFileError(f"{path} belongs to another user")
    if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise UntrustedFileError(f"{path} can be written by others; run: chmod go-w")
