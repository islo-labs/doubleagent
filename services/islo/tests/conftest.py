import pytest

from scripts.testing import running_server


@pytest.fixture
def server():
    with running_server(record=True) as server:
        yield server


@pytest.fixture
def store(server):
    return server.store


@pytest.fixture
def http(server):
    return server.base_url
