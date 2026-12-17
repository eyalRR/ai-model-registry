"""Shared model selection for Python 3.10+."""
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from urllib.request import urlopen

BUNDLE = Path(__file__).with_name("models.json")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
LIMIT = 1024 * 1024
log = logging.getLogger(__name__)


def validate(data):
    # version is optional, so older releases without it stay valid.
    if (not isinstance(data, dict) or data.keys() - {"version"} != {"schema_version", "providers"}
            or isinstance(data["schema_version"], bool) or data["schema_version"] != 1):
        raise ValueError("Expected registry schema version 1")
    if "version" in data and not (isinstance(data["version"], str) and LABEL.fullmatch(data["version"])):
        raise ValueError("Invalid registry version")
    providers = data["providers"]
    if not isinstance(providers, dict) or not providers:
        raise ValueError("Expected providers")
    for provider, tiers in providers.items():
        if not NAME.fullmatch(provider) or not isinstance(tiers, dict) or not tiers:
            raise ValueError(f"Invalid provider {provider!r}")
        for tier, model in tiers.items():
            if not NAME.fullmatch(tier) or not isinstance(model, str) or not MODEL.fullmatch(model):
                raise ValueError(f"Invalid mapping for {provider}/{tier}")
    return data


def select_model(data, provider, tier):
    try:
        return data["providers"][provider][tier]
    except KeyError:
        raise ValueError(f"No model configured for {provider}/{tier}") from None


def read(stream):
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Registry too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except RecursionError as error:
        raise ValueError("Registry JSON is nested too deeply") from error
    return validate(data)


class Registry:
    def __init__(self, url=None, *, cache=None, interval=300, timeout=5):
        if interval <= 0 or timeout <= 0:
            raise ValueError("Expected positive interval and timeout in seconds")
        self.url, self.timeout = url, timeout
        self.cache = Path(cache) if cache else None
        self._lock = Lock()
        self._stop = Event()
        with BUNDLE.open("rb") as file:
            self._data = read(file)
        if self.cache:
            if self.cache.resolve() == BUNDLE.resolve():
                raise ValueError("Cache must be separate from models.json")
            try:
                with self.cache.open("rb") as file:
                    self._data = read(file)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as error:
                log.warning("Ignoring invalid cache: %s", error)
        if url:
            self.refresh()
            Thread(target=self._poll, args=(interval,), daemon=True).start()

    def _poll(self, interval):
        while not self._stop.wait(interval):
            self.refresh()

    def close(self):
        self._stop.set()

    def model(self, provider, tier):
        return select_model(self._data, provider, tier)

    @property
    def version(self):
        """The version of the map in use, or None for a release without one."""
        return self._data.get("version")

    def refresh(self):
        if not self.url:
            return False
        with self._lock:
            try:
                with urlopen(self.url, timeout=self.timeout) as response:
                    if response.status != 200:
                        raise ValueError(f"Unexpected HTTP {response.status}")
                    candidate = read(response)
            except Exception as error:
                log.warning("Keeping previous registry: %s", error)
                return False
            self._data = candidate
            if self.cache:
                try:
                    self.cache.parent.mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(dir=self.cache.parent) as directory:
                        temp = Path(directory) / "models.json"
                        # The persisted map must also fit the size limit on restart.
                        temp.write_text(json.dumps(candidate, separators=(",", ":")), encoding="utf-8")
                        os.replace(temp, self.cache)
                except OSError as error:
                    log.warning("Could not persist registry: %s", error)
            return True


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Validate a model dictionary.")
    parser.add_argument("path", nargs="?", type=Path, default=BUNDLE)
    with parser.parse_args().path.open("rb") as file:
        read(file)
