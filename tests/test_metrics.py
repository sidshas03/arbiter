from arbiter.core.metrics import Registry


def test_counter_tracks_and_renders_by_label():
    r = Registry()
    c = r.counter("arbiter_x_total", "an example counter")
    c.inc(outcome="verified")
    c.inc(outcome="verified")
    c.inc(outcome="contradiction")

    assert c.value(outcome="verified") == 2
    assert c.value(outcome="contradiction") == 1

    text = r.render()
    assert "# TYPE arbiter_x_total counter" in text
    assert 'arbiter_x_total{outcome="verified"} 2' in text
    assert 'arbiter_x_total{outcome="contradiction"} 1' in text


def test_unlabelled_counter_renders_zero_line_when_empty():
    r = Registry()
    r.counter("arbiter_y_total", "help")
    assert "arbiter_y_total 0" in r.render()


def test_histogram_buckets_sum_and_count():
    r = Registry()
    h = r.histogram("arbiter_t_seconds", "latency")
    h.observe(0.002)
    h.observe(0.2)
    h.observe(2.0)

    text = r.render()
    assert "# TYPE arbiter_t_seconds histogram" in text
    assert "arbiter_t_seconds_count 3" in text
    assert 'arbiter_t_seconds_bucket{le="+Inf"} 3' in text
    # 0.002s falls into the 0.005 bucket, so cumulative there is at least 1
    assert 'arbiter_t_seconds_bucket{le="0.005"} 1' in text


def test_label_values_are_escaped():
    r = Registry()
    c = r.counter("arbiter_z_total", "help")
    c.inc(path='a"b')
    assert 'a\\"b' in r.render()
