# DoubleAgent Python service SDK

Build a single fake with isolated runs using Python 3.10+ and the standard
library. The SDK has no runtime dependencies. It extracts the eval fake's run
state, transaction and route concepts without importing its runner, registry,
vendor implementations, TLS front or call log.

From a checkout of `islo-labs/doubleagent`:

```bash
python3 -m venv /tmp/da-sdk-env
. /tmp/da-sdk-env/bin/activate
pip install ./sdk/python
python3 -m doubleagent_sdk new ./services/my-fake --name my-fake
doubleagent start --local ./services/my-fake
doubleagent stop my-fake
doubleagent contract my-fake
```

The generated fake imports only the installed package. The template is included
in its wheel; it does not depend on the source checkout. Package publication is
separate work: for now install it from this repository or a wheel built from it.

See the [author guide](../../docs/python-sdk.md) and
[service protocol](../../docs/service-protocol.md). To run the SDK checks after
installing it, use `python3 -m unittest discover -s sdk/python/tests -v`.
