from plusvibe_gw.ratelimit import RateLimiter


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_burst_is_free_then_paced():
    clock = FakeClock()
    limiter = RateLimiter(rate=5, sleep=clock.sleep, clock=clock)

    for _ in range(5):
        assert limiter.acquire() == 0.0  # burst capacity

    waited = limiter.acquire()
    assert waited > 0
    assert clock.now == waited


def test_refills_over_time():
    clock = FakeClock()
    limiter = RateLimiter(rate=5, sleep=clock.sleep, clock=clock)
    for _ in range(5):
        limiter.acquire()

    clock.now += 1.0  # a full second regenerates the bucket
    assert limiter.acquire() == 0.0


def test_cost_is_charged():
    clock = FakeClock()
    limiter = RateLimiter(rate=5, sleep=clock.sleep, clock=clock)
    limiter.acquire(cost=4)
    limiter.acquire(cost=1)
    assert limiter.acquire() > 0


def test_cost_above_capacity_is_clamped_not_deadlocked():
    clock = FakeClock()
    limiter = RateLimiter(rate=5, sleep=clock.sleep, clock=clock)
    limiter.acquire(cost=99)  # would never be satisfiable if not clamped
