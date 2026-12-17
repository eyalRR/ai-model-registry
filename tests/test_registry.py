import json
import os
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from model_registry import BUNDLE, LIMIT, Registry, validate

DEFAULTS = json.loads(BUNDLE.read_text())
KEY = "anthropic balanced"
COMMANDS = {"python": [sys.executable, "-m", "examples.pilot"], "node": ["node", "examples/pilot.mjs"]}


def mapping(model):
    return json.dumps({"schema_version": 1, "providers": {
        "anthropic": {"balanced": model}, "openai": {"balanced": "other"}
    }}).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        with self.server.changed:
            payload = self.server.payload
            self.server.requests[self.path] += 1
            self.server.changed.notify_all()
        if payload is None:
            self.send_error(503)
            return
        if payload == b"slow":
            time.sleep(1.5)
            payload = mapping("too-late")
        try:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)
        except ConnectionError:
            pass


class RegistryTest(unittest.TestCase):
    def test_schema_parity(self):
        bad = [None, {}, [], {"schema_version": True, "providers": DEFAULTS["providers"]},
               dict(DEFAULTS, extra=1), dict(DEFAULTS, version=1), dict(DEFAULTS, version=""),
               dict(DEFAULTS, version="bad version"), dict(DEFAULTS, version="x" * 65)]
        for providers in [{}, [], {"bad name": {"fast": "ok"}}, {"a": {}},
                          {"a": {"": "x"}}, {"a": {"fast": 1}}, {"a": {"fast": " "}}]:
            bad.append(dict(DEFAULTS, providers=providers))
        for data in bad:
            with self.assertRaises(ValueError):
                validate(data)
        subprocess.run(["node", "--input-type=module", "-e", """
          import {validate} from './model_registry.mjs'
          import assert from 'node:assert/strict'
          for (const data of JSON.parse(process.argv[1])) assert.throws(() => validate(data))
        """, json.dumps(bad)], check=True)

    def test_version(self):
        unversioned = json.loads(mapping("x"))
        self.assertEqual(validate(unversioned), unversioned)
        self.assertRegex(DEFAULTS["version"], r"^models-")
        self.assertEqual(Registry().version, DEFAULTS["version"])
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "models.json"
            cache.write_bytes(mapping("x"))
            self.assertIsNone(Registry(cache=cache).version)
        subprocess.run(["node", "--input-type=module", "-e", """
          import {createRegistry, validate} from './model_registry.mjs'
          import assert from 'node:assert/strict'
          const [expected, unversioned] = JSON.parse(process.argv[1])
          validate(unversioned)
          assert.equal((await createRegistry()).version, expected)
        """, json.dumps([DEFAULTS["version"], unversioned])], check=True)

    def test_validate_release_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "release candidate.json"
            for cmd in ([sys.executable, "model_registry.py"], ["node", "model_registry.mjs"]):
                for payload, valid in [(mapping("new-id"), True), (b"{}", False),
                                       (b" " * LIMIT + mapping("large"), False)]:
                    with self.subTest(cmd=cmd, valid=valid, size=len(payload)):
                        path.write_bytes(payload)
                        result = subprocess.run([*cmd, str(path)], capture_output=True)
                        self.assertEqual(result.returncode == 0, valid, result.stderr)


class Pilot:
    def __init__(self, cmd, env):
        self.app = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True)
        self.lines = Queue()
        self.reader = threading.Thread(target=self.read_lines, daemon=True)
        self.reader.start()

    def read_lines(self):
        for line in self.app.stdout:
            self.lines.put(line.strip())
        self.lines.put(None)

    def request(self, key):
        print(key, file=self.app.stdin, flush=True)
        try:
            line = self.lines.get(timeout=5)
        except Empty:
            raise AssertionError(f"Pilot stalled: {self.app.args}") from None
        if line is None:
            raise AssertionError(f"Pilot exited: {self.app.args}")
        return line

    def stop(self):
        if self.app.stdin.closed:
            return
        self.app.stdin.close()
        try:
            self.app.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.app.kill()
            self.app.wait()
        self.reader.join()
        self.app.stdout.close()


class LiveClientsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache_dir = Path(tmp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.changed = threading.Condition()
        self.server.requests = Counter()
        self.server.payload = None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def start(self):
        self.apps = []
        for client, cmd in COMMANDS.items():
            url = f"http://127.0.0.1:{self.server.server_port}/{client}/models.json"
            env = dict(os.environ, MODELS_URL=url, INTERVAL_MS="75", TIMEOUT_MS="500",
                       MODELS_CACHE=str(self.cache_dir / client))
            app = Pilot(cmd, env)
            self.apps.append(app)
            self.addCleanup(app.stop)

    def publish(self, payload):
        with self.server.changed:
            self.server.payload = payload
            self.server.requests.clear()
            # A second poll means each client finished processing its first attempt.
            observed = self.server.changed.wait_for(
                lambda: all(self.server.requests[f"/{client}/models.json"] >= 2 for client in COMMANDS),
                timeout=8)
        self.assertTrue(observed, "Both clients must poll the new release")

    def expect(self, expected, key=KEY):
        deadline = time.monotonic() + 4
        while True:
            values = [app.request(key) for app in self.apps]
            if values == [expected] * 2 or time.monotonic() > deadline:
                self.assertEqual(values, [expected] * 2)
                return
            time.sleep(.04)

    def test_live_clients(self):
        self.start()
        for provider, tiers in DEFAULTS["providers"].items():
            for tier, model in tiers.items():
                self.expect(model, f"{provider} {tier}")
        self.publish(mapping("updated"))
        self.expect("updated")
        self.expect("other", "openai balanced")
        self.expect("No model configured for anthropic/fast", "anthropic fast")
        for payload in [b"{", mapping("bad id"), b"\xff", b" " * (LIMIT + 1), None, b"slow"]:
            with self.subTest(failure=str(payload[:10]) if payload else "HTTP 503"):
                self.publish(payload)
                self.expect("updated")
                for client in COMMANDS:
                    self.assertEqual(json.loads((self.cache_dir / client).read_bytes()),
                                     json.loads(mapping("updated")))
        self.publish(mapping("retired"))
        self.expect("anthropic/balanced: model retired unavailable")
        self.publish(BUNDLE.read_bytes())
        self.expect(DEFAULTS["providers"]["anthropic"]["balanced"])

    def test_restart_with_near_limit_release(self):
        data = json.loads(mapping("cached"))
        data["providers"]["anthropic"].update({f"t{i:04}": "x" * 248 for i in range(4040)})
        payload = json.dumps(data, separators=(",", ":")).encode()
        self.assertLessEqual(len(payload), LIMIT)
        self.assertGreater(len(json.dumps(data)), LIMIT)
        self.start()
        self.publish(payload)
        self.expect("cached")
        self.publish(None)
        for app in self.apps:
            app.stop()
        self.start()
        self.expect("cached")

    def test_corrupt_cache_offline(self):
        for client in COMMANDS:
            (self.cache_dir / client).write_bytes(b"[" * 2000 + b"]" * 2000)
        self.start()
        self.expect(DEFAULTS["providers"]["anthropic"]["balanced"])
