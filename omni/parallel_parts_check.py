"""Check the frozen ARM64 timing decomposition without changing its performance score."""
if __package__:
    from . import parallel_lut_check
else:
    import parallel_lut_check


TARGETS = ('7tiles', 'wide')


def require(condition):
    if not condition:
        raise ValueError('invalid parallel timing decomposition')


def components(span):
    """Return twice the batch times in ns, retaining exact half-ns medians."""
    release = span['release']
    _, starts, ends = zip(*span['workers'])
    require(len(starts) == 4 and min(ends) > max(starts))
    durations = [end - start for start, end in zip(starts, ends)]
    longest = max(durations)
    wall = 2 * (max(ends) - release)
    middle = sum(durations) - min(durations) - longest
    gap = 2 * longest - middle
    residual = 2 * (max(ends) - longest - release)
    require(0 <= residual <= 2 * (max(starts) - release))
    require(wall == middle + gap + residual)
    return wall, middle, gap, residual


def total(rows):
    return [sum(column) for column in zip(*rows)]


def matches(delta):
    wall, _, gap, _ = delta
    return wall > 0 and 2 * gap > wall


def quantization(delta, scale, count):
    # One timestamp interval is 1000 ns. Each paired difference of means
    # retains its full worst-case error even with many repeated batches.
    wall, _, gap, _ = delta
    margin = 2 * gap - wall
    tick = 1000 * count * scale
    if wall > 2 * tick and margin > 10 * tick:
        return 'pass'
    if wall <= -2 * tick or margin <= -10 * tick:
        return 'fail'
    return 'uncertain'


def checked_deltas(raw, shape, group):
    require(type(group) is dict and set(group) == {'pairs', 'repeats'})
    repeats = group['repeats']
    pairs = group['pairs']
    require(type(repeats) is int and type(pairs) is list and len(pairs) == 50)
    deltas = []
    for block in raw['blocks']:
        original = block['raw'][shape]
        require(original['repeats'] == repeats)
        for source in original['pairs']:
            pair = pairs[len(deltas)]
            require(type(pair) is dict and set(pair) == {'order', 'a', 'b'})
            require(pair['order'] == source['order'])
            sides = []
            for key in ('a', 'b'):
                claimed = pair[key]
                require(type(claimed) is list and all(type(x) is int for x in claimed))
                times = total(components(span) for span in source[key]['spans'])
                require(claimed == times)
                sides.append(times)
            # Both sides have the same denominator 2 * repeats, shared by
            # every pair of this shape. Keep numerators until presentation.
            deltas.append([b - a for a, b in zip(*sides)])
    require(len(deltas) == 50)
    return deltas


def replay(raw, doc):
    prior = parallel_lut_check.verify(raw)
    require(prior['output_verified'] and not any(prior['overlap_failures'].values()))
    require(type(doc) is dict and set(doc) == {'loads'})
    loads = doc['loads']
    require(type(loads) is dict and set(loads) == set(prior['measured_batches']))
    result = dict(totals_ns={}, order_ns={}, block_ns={}, counterexamples={},
                  block_failures={}, order_flip=[], quantized={}, batches=0, pairs=0)
    passed = {}
    for shape, batches in prior['measured_batches'].items():
        rows = checked_deltas(raw, shape, loads[shape])
        scale = 2 * loads[shape]['repeats']
        require(batches == scale * len(rows))
        result['batches'] += batches
        result['pairs'] += len(rows)

        def ns(values):
            return [round(v / scale, 3) for v in values]

        delta = total(rows)
        # Prior verification enforces alternating AB/BA, starting with AB
        # in each ten-pair block. The signed differences always mean B - A.
        orders = {'AB': total(rows[::2]), 'BA': total(rows[1::2])}
        blocks = [total(rows[i:i + 10]) for i in range(0, len(rows), 10)]
        require(total(orders.values()) == delta == total(blocks))
        result['totals_ns'][shape] = ns(delta)
        result['order_ns'][shape] = {k: ns(v) for k, v in orders.items()}
        result['block_ns'][shape] = [ns(row) for row in blocks]
        result['counterexamples'][shape] = [i for i, r in enumerate(rows, 1) if not matches(r)]
        result['block_failures'][shape] = [i for i, r in enumerate(blocks, 1) if not matches(r)]
        passed[shape] = matches(delta)
        if any(matches(v) != passed[shape] for v in orders.values()):
            result['order_flip'].append(shape)
        result['quantized'][shape] = quantization(delta, scale, len(rows))

    if not all(passed[k] for k in TARGETS):
        result['verdict'] = 'refuted'
    elif any(k in result['order_flip'] or result['quantized'][k] != 'pass' for k in TARGETS):
        result['verdict'] = 'undetermined'
    else:
        result['verdict'] = 'supported'
    return result


def verify(raw, doc):
    """Rebuild all summaries from original timestamps, rejecting incomplete records."""
    try:
        return replay(raw, doc)
    except (TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError('incomplete parallel timing decomposition') from exc
