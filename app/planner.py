import hashlib
import random
import time

from app.config import Settings


def plan_cost_ms(prompt: str, steps: int, settings: Settings) -> int:
    """Deterministically decide planning cost for a request.

    The decision is derived from prompt+steps+seed so the same request sequence
    produces the same cost profile on every run (important for experiments).
    """
    seed_material = f"{settings.plan_seed}|{steps}|{prompt}".encode()
    digest = hashlib.sha256(seed_material).hexdigest()
    # Use digest to seed a local RNG so decision is stable and independent.
    rng = random.Random(int(digest[:16], 16))
    if rng.random() < settings.plan_long_ratio:
        return settings.plan_long_ms
    return settings.plan_short_ms


def simulate_planning(prompt: str, steps: int, settings: Settings) -> int:
    """CPU-bound busy loop to simulate planning work. Returns cost in ms.

    This is an intentional workload simulator (NOT real planning). It blocks the
    worker process to create measurable CPU load on the API replica.
    """
    cost_ms = plan_cost_ms(prompt, steps, settings)
    deadline = time.perf_counter() + (cost_ms / 1000.0)
    x = 0
    # Deterministic-ish busy work: repeated hashing. Check time periodically.
    i = 0
    payload = f"{prompt}:{steps}".encode()
    while time.perf_counter() < deadline:
        h = hashlib.sha256(payload + str(i).encode()).digest()
        x ^= h[0]
        i += 1
    # prevent optimization (no-op use)
    if x == 256:
        print("impossible")
    return cost_ms
