from threading import Thread

import pytest
from doubleagent_sdk import Server

from linear.service import Linear


@pytest.fixture
def server():
    server = Server(("127.0.0.1", 0), Linear(), control_token="control")
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def store(server):
    return server.store


@pytest.fixture
def http(server):
    return server.base_url
