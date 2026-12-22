"""Stand-in for the Unix module fcntl, for running the tests on Windows.

Home Assistant imports fcntl for the lock that prevents two instances on one
configuration directory. The tests never take that lock. Home Assistant does
not support Windows; this file only lets its test plugin load there.
"""

LOCK_SH = 1
LOCK_EX = 2
LOCK_NB = 4
LOCK_UN = 8


def flock(_fd, _operation):
    raise OSError("fcntl.flock is not available on Windows")
