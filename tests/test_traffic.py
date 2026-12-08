from backend.services.traffic import CounterSample, calculate_rates


def test_64_bit_counter_rate():
    previous = CounterSample(in_octets=1000, out_octets=2000, timestamp=0)
    current = CounterSample(in_octets=3000, out_octets=4000, timestamp=2)
    assert calculate_rates(previous, current) == (8000.0, 8000.0)


def test_counter_wraparound():
    previous = CounterSample(in_octets=2**32 - 10, out_octets=2**32 - 20, timestamp=10)
    current = CounterSample(in_octets=5, out_octets=10, timestamp=11)
    down, up = calculate_rates(previous, current, counter_bits=32)
    assert down == 120.0
    assert up == 240.0


def test_invalid_elapsed_is_zero():
    sample = CounterSample(1, 1, 2)
    assert calculate_rates(sample, CounterSample(2, 2, 2)) == (0.0, 0.0)
