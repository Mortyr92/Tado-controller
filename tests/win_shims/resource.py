"""Stand-in for the Unix module resource, for running the tests on Windows.

Home Assistant imports it to raise the limit of open files at start. The
tests never do that. See fcntl.py in this directory.
"""

RLIMIT_NOFILE = 7
RLIM_INFINITY = -1

error = OSError


def getrlimit(_resource):
    return (RLIM_INFINITY, RLIM_INFINITY)


def setrlimit(_resource, _limits):
    return None
