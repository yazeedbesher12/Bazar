"""Launch unchanged source services on loopback with temporary isolated databases."""

import importlib.util
import logging
import os
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Thread
from uuid import uuid4

from werkzeug.serving import make_server


ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def service(directory, kind, environment, server=None):
    name = f"lab2_{kind}_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, ROOT / kind / "app.py")
    module = importlib.util.module_from_spec(spec)
    previous = {key: os.environ.get(key) for key in environment}
    try:
        os.environ.update(environment)
        spec.loader.exec_module(module)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    logfile = Path(directory) / f"{kind}.log"
    handler = logging.FileHandler(logfile, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    module.app.logger.addHandler(handler)
    module.app.logger.setLevel(logging.INFO)
    module.app.logger.propagate = False
    if server is None:
        server = make_server("127.0.0.1", 0, module.app, threaded=True)
    else:
        server.app = module.app
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", str(logfile)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        module.app.logger.removeHandler(handler)
        handler.close()


@contextmanager
def host_fixture():
    # Each cache mode gets its own databases and independently loaded Flask state.
    with tempfile.TemporaryDirectory(prefix="bazar-lab2-") as temporary, ExitStack() as stack:
        config = {"disposable": True, "scope": "single-replica-host",
                  "automatic_invalidation": False, "modes": {}}
        for mode in ("enabled", "disabled"):
            directory = Path(temporary) / mode
            directory.mkdir()
            catalog, catalog_log = stack.enter_context(service(directory, "catalog", {
                "CATALOG_FRONTEND_URLS": "", "CATALOG_DB_PATH": str(directory / "catalog.sqlite3")}))
            order, order_log = stack.enter_context(service(directory, "order", {
                "ORDER_DB_PATH": str(directory / "order.sqlite3"), "CATALOG_URL": catalog}))
            frontend, frontend_log = stack.enter_context(service(directory, "frontend", {
                "CATALOG_URL": catalog, "ORDER_URL": order, "CATALOG_URLS": "", "ORDER_URLS": "",
                "CACHE_ENABLED": "true" if mode == "enabled" else "false", "CACHE_CAPACITY": "128"}))
            config["modes"][mode] = {"frontend_url": frontend, "frontend_log": frontend_log,
                                      "catalog_urls": [catalog], "order_urls": [order],
                                      "catalog_logs": [catalog_log], "order_logs": [order_log]}
        yield config
