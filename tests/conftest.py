"""Shared test setup."""

from __future__ import annotations

try:
    import pytest_socket
except ImportError:  # the environment without Home Assistant
    pytest_socket = None

if pytest_socket is not None:
    # The Home Assistant test plugin forbids the creation of sockets before
    # each test. These tests need sockets: they talk to a HomeKit bridge on
    # 127.0.0.1, and the event loop of Windows needs a socket pair for itself.
    # The plugin's other rule stays in force: a test connects to 127.0.0.1 only.
    pytest_socket.disable_socket = lambda *args, **kwargs: None
