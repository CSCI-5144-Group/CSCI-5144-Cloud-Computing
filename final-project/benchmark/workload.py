"""Create a reproducible block trace for the in-container reader."""
import random
import struct


def make_trace(case, read_size_kib, seed, path):
    read_bytes = read_size_kib * 1024
    payload_bytes = case["payload_size_mib"] * 1024 * 1024
    total_blocks = payload_bytes // read_bytes
    blocks = total_blocks * case["access_density_pct"] // 100
    if case["access_pattern"] == "random_scattered":
        order = random.Random(seed).sample(range(total_blocks), blocks)
    else:
        order = range(blocks)
    with path.open("wb") as stream:
        for block in order:
            stream.write(struct.pack("<Q", block * read_bytes))
    return {"read_bytes": blocks * read_bytes,
            "realized_density_pct": blocks * 100 / total_blocks}
