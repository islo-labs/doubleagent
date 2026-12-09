"""Linear service entry point (plain HTTP; routing and TLS belong to the gateway)."""

from doubleagent_sdk import serve

from linear.service import Linear

if __name__ == "__main__":
    serve(Linear())
