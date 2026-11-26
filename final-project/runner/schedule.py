"""Build deterministic condition pairs and balance strategy order by block."""
import random
from dataclasses import dataclass

from .config import identifier


@dataclass(frozen=True)
class Pair:
    id: str
    block: int
    case: dict
    trace_seed: int
    strategies: tuple


def build_schedule(config):
    seed = config["protocol"]["run_order_seed"]
    randomizer = random.Random(seed)
    strategies = ("full_pull", "lazy_loading")
    reverse_even = {
        identifier(case): randomizer.choice((False, True))
        for case in config["cases"]
    }
    pairs = []
    for block in range(1, config["repetitions"] + 1):
        cases = list(config["cases"])
        randomizer.shuffle(cases)
        for case in cases:
            case_id = identifier(case)
            pair_id = f"b{block:02d}-{case_id[:12]}"
            trace_seed = int(identifier([seed, case_id, block])[:16], 16)
            order = strategies if bool(block % 2) == reverse_even[case_id] else strategies[::-1]
            pairs.append(Pair(pair_id, block, case, trace_seed, order))
    return pairs
