"""Standalone Islo HTTP service; the gateway selects its upstream and run."""

from doubleagent_sdk import serve

from islo.service import Islo

if __name__ == "__main__":
    serve(Islo())
