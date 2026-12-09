"""Private in-process HTTP server for measurement scripts and focused tests."""

from contextlib import contextmanager
from threading import Thread

from doubleagent_sdk import Server

from linear.service import Linear


@contextmanager
def running_server(world=None):
    server = Server(("127.0.0.1", 0), Linear(), control_token="control")
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        run = server.store.seed(world) if world is not None else None
        yield server.base_url, server.store, run
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
