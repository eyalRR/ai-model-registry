"""One simulated provider request per input line."""
import os
import sys
from model_registry import Registry


def request(registry, provider, tier, send):
    model = registry.model(provider, tier)
    try:
        return send(model)
    except LookupError as error:  # Replace with your SDK's model-not-found error.
        raise RuntimeError(f"{provider}/{tier}: model {model} unavailable") from error


def simulate(model):
    if model == "retired":
        raise LookupError(model)
    return model


if __name__ == "__main__":
    registry = Registry(os.getenv("MODELS_URL"), cache=os.getenv("MODELS_CACHE"),
                        interval=float(os.getenv("INTERVAL_MS", 300000)) / 1000,
                        timeout=float(os.getenv("TIMEOUT_MS", 5000)) / 1000)
    try:
        for line in sys.stdin:
            try:
                print(request(registry, *line.split(), simulate), flush=True)
            except (ValueError, RuntimeError, TypeError) as error:
                print(error, flush=True)
    finally:
        registry.close()
