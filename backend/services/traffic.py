from dataclasses import dataclass


@dataclass
class CounterSample:
    in_octets: int
    out_octets: int
    timestamp: float


def _delta(current: int, previous: int, bits: int) -> int:
    if current >= previous:
        return current - previous
    return (1 << bits) - previous + current


def calculate_rates(previous: CounterSample, current: CounterSample, counter_bits: int = 64) -> tuple[float, float]:
    elapsed = current.timestamp - previous.timestamp
    if elapsed <= 0:
        return 0.0, 0.0
    return _delta(current.in_octets, previous.in_octets, counter_bits) * 8 / elapsed, _delta(current.out_octets, previous.out_octets, counter_bits) * 8 / elapsed
