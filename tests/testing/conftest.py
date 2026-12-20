import ipaddress
import socket

import pytest

from cel.testing import FakeGraphAPI
from tests.testing.support import Replica

_LOCAL_HOSTS = {"localhost", "testserver"}


def _is_local(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode()
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_langsmith_upload(monkeypatch):
    """MessageGateway posts a LangSmith run per message even with tracing off."""
    from langsmith.run_trees import RunTree

    monkeypatch.setattr(RunTree, "post", lambda self, *args, **kwargs: None)


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch, no_langsmith_upload):
    """Fails any DNS lookup or connection that leaves the machine."""
    attempts = []
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            attempts.append(host)
            raise OSError(f"External DNS lookup blocked in tests: {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    def guard(address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            attempts.append(address[0])
            raise OSError(f"External connection blocked in tests: {address}")

    def guarded_connect(self, address):
        guard(address)
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        guard(address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    yield attempts
    assert attempts == [], f"Tests tried to reach external hosts: {attempts}"


@pytest.fixture
def graph():
    with FakeGraphAPI() as fake:
        yield fake


@pytest.fixture
def replica(graph):
    return Replica(graph)
