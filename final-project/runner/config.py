"""Validate and expand a versioned experiment profile."""
import hashlib
import itertools
import json

AXES = (
    "access_density_pct", "access_pattern", "bandwidth_mbps",
    "payload_size_mib", "rtt_ms",
)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identifier(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def validate_axes(matrix):
    if set(matrix) != set(AXES):
        raise ValueError(f"Matrix must define exactly {', '.join(AXES)}")
    for axis in AXES:
        values = matrix[axis]
        if not isinstance(values, list) or not values:
            raise ValueError(f"{axis} must be a nonempty list")
        if axis == "access_pattern":
            valid = all(value in ("sequential", "random_scattered") for value in values)
        else:
            valid = all(type(value) is int and value > 0 for value in values)
            if axis == "access_density_pct" and valid:
                valid = max(values) <= 100
        if not valid or len(set(values)) != len(values):
            raise ValueError(f"Invalid or duplicate values for {axis}")


def load_profile(path, name):
    config = json.loads(path.read_text())
    if config["schema_version"] != 1:
        raise ValueError("Unsupported experiment schema version")
    if name not in config["profiles"]:
        raise ValueError(f"Unknown profile {name!r}")
    if not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Profile names must be path-safe")
    matrix = config["matrix"]
    validate_axes(matrix)
    profile = config["profiles"][name]
    repetitions = profile["repetitions"]
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError("repetitions must be a positive integer")
    selected = profile.get("select", {})
    for axis, values in selected.items():
        if (axis not in matrix or not isinstance(values, list) or not values
                or any(type(value) is not type(matrix[axis][0]) or value not in matrix[axis]
                       for value in values)):
            raise ValueError(f"Invalid profile selection for {axis}")
    cases = [dict(zip(AXES, values)) for values in itertools.product(
        *(selected.get(axis, matrix[axis]) for axis in AXES))]
    for case in profile.get("extra_cases", []):
        if set(case) != set(AXES) or any(
            type(case[axis]) is not type(matrix[axis][0]) or case[axis] not in matrix[axis]
            for axis in AXES
        ):
            raise ValueError(f"Invalid extra case: {case}")
        cases.append(case)
    if len({identifier(case) for case in cases}) != len(cases):
        raise ValueError("Profile contains duplicate conditions")

    if config["protocol"]["start_sequence"] != ["cold", "warm_restart"]:
        raise ValueError("The start sequence must be cold followed by warm_restart")
    strategies = config["strategies"]
    if (set(strategies) != {"full_pull", "lazy_loading"}
            or strategies["full_pull"]["snapshotter"] != "overlayfs"
            or strategies["lazy_loading"]["snapshotter"] != "soci"
            or strategies["lazy_loading"]["index_manifest_version"] != 2):
        raise ValueError("Expected OverlayFS and SOCI Index Manifest v2")
    lazy = strategies["lazy_loading"]
    if any(type(lazy[key]) is not int or lazy[key] < 1
           for key in ("span_size_mib", "min_layer_size_mib")):
        raise ValueError("SOCI size settings must be positive integers")
    if type(lazy["background_fetch"]) is not bool:
        raise ValueError("background_fetch must be a boolean")
    if config["image"]["layer_format"] != "tar+gzip":
        raise ValueError("The image builder supports tar+gzip")
    workload = config["workload"]
    read_kib = workload["read_size_kib"]
    if type(read_kib) is not int or not 1 <= read_kib <= 16384:
        raise ValueError("read_size_kib must be between 1 and 16384")
    for case in cases:
        size_kib = case["payload_size_mib"] * 1024
        if size_kib % read_kib or size_kib // read_kib * case["access_density_pct"] < 100:
            raise ValueError(f"Payload and density must allow whole read blocks: {case}")
    for seed in (workload["payload_seed"], config["protocol"]["run_order_seed"]):
        if type(seed) is not int or seed < 0:
            raise ValueError("Seeds must be nonnegative integers")
    timeout = config["protocol"]["trial_timeout_s"]
    environment = config["environment"]
    tolerance = environment["rtt_tolerance_ms"]
    ratio = environment["min_bandwidth_ratio"]
    if type(timeout) is not int or timeout < 1:
        raise ValueError("trial_timeout_s must be a positive integer")
    if type(tolerance) not in (int, float) or not 0 < tolerance < 1000:
        raise ValueError("Invalid RTT calibration tolerance")
    if type(ratio) not in (int, float) or not 0 < ratio <= 1:
        raise ValueError("min_bandwidth_ratio must be in (0, 1]")
    resolved = {key: value for key, value in config.items() if key not in ("profiles", "matrix")}
    return {**resolved, "profile": name, "repetitions": repetitions, "cases": cases}
