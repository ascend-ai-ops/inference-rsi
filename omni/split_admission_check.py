"""Replay dispatch, per-lane capacity and returned results without timeout inference."""
from collections import Counter


IMAGES = ['i0', 'i1', 'i2', 'i3', 'i4']
REQUESTS = IMAGES + ['t']
STEPS = ('enq', 'get', 'dispatch', 'start', 'end', 'out')
POOLS = {'image': 4, 'text': 1}


def require(condition):
    if not condition:
        raise ValueError('invalid split admission evidence')


def over_budget(actual, budget):
    require(type(actual) is dict and set(actual) == set(budget))
    require(all(type(v) is int and v >= budget[k] for k, v in actual.items()))
    return actual != budget


def check_case(case, split):
    image, text = ('image', 'text') if split else ('all', 'all')
    limits = POOLS if split else {'all': 5}
    exceeded = over_budget(case['limits'], limits)
    exceeded |= over_budget(case['pools'], POOLS)
    exceeded |= over_budget(case['workers'], POOLS)
    require(type(case['drivers']) is int and case['drivers'] >= len(limits))
    exceeded |= case['drivers'] > len(limits)
    require(type(case['events']) is list and type(case['results']) is list)
    at = {k: {} for k in (*STEPS, 'release')}
    waiting, wakes = {}, []
    snapshot = None
    idle = duplicate = False

    def lane_for(key):
        return text if key == 't' else image

    def outstanding(step, done, lane):
        return [k for k in at[step] if k not in at[done] and lane_for(k) == lane]

    for pos, event in enumerate(case['events']):
        require(type(event) is list and len(event) == 3)
        kind, lane, detail = event
        require(lane in limits)
        if kind == 'idle':
            require(not idle and lane == text and detail == 'text')
            require(set(at['start']) == set(IMAGES[:4]) and not at['release'])
            require(list(at['enq']) == IMAGES[:4])
            idle = True
        elif kind == 'wait':
            require(lane not in waiting and type(detail) is list)
            require(len(detail) == case['limits'][lane])
            require(detail == [k for k in at['dispatch'] if lane_for(k) == lane and k in detail])
            # Completion can precede the callback that removes a pending task.
            require(set(outstanding('dispatch', 'end', lane)) <= set(detail))
            waiting[lane] = detail
        elif kind == 'wake':
            require(lane in waiting and detail is None)
            if lane == image:
                wakes.append((pos, waiting[lane]))
            del waiting[lane]
        elif kind == 'snapshot':
            require(snapshot is None and lane == image and lane in waiting)
            require('t' in at['enq'] and not at['release'])
            require(type(detail) is dict and set(detail) == {'pending', 'queued', 'running'})
            require(detail['pending'] == waiting[lane])
            require(detail['queued'] == outstanding('enq', 'get', lane))
            require(type(detail['running']) is list and
                    sorted(detail['running']) == sorted(outstanding('start', 'end', lane)))
            require(sorted(detail['running']) == IMAGES[:4])
            snapshot = detail
        else:
            require(kind in at)
            if kind == 'dispatch':
                require(type(detail) is list and len(detail) == 2)
                key, pool = detail
                require(pool == ('text' if key == 't' else 'image'))
            else:
                key = detail
            require(key in REQUESTS and lane == lane_for(key))
            if key in at[kind]:
                require(kind != 'release')
                duplicate = True
                continue
            if kind in ('get', 'dispatch'):
                require(lane not in waiting)
            if kind == 'release':
                require(key in IMAGES and key in at['start'] and key not in at['end'])
            elif kind != 'enq':
                require(key in at[STEPS[STEPS.index(kind) - 1]])
                if kind == 'end' and key in IMAGES:
                    require(key in at['release'])
            at[kind][key] = pos
            if kind == 'start':
                running = set(at['start']) - set(at['end'])
                exceeded |= len(running.intersection(IMAGES)) > 4

    require(idle and not waiting and list(at['enq']) == REQUESTS)
    require(all(set(at[k]) == set(REQUESTS) for k in STEPS))
    require(list(at['release']) == IMAGES)
    for lane in limits:
        require([k for k in at['get'] if lane_for(k) == lane] ==
                [k for k in at['dispatch'] if lane_for(k) == lane])

    first = at['release']['i0']
    require(at['enq']['t'] < first)
    require(max(at['start']['i4'], at['out']['t']) < at['release']['i1'])
    early = at['out']['t'] < first
    queued = ['i4'] if split else ['t']
    pending = IMAGES[:4] if split else IMAGES
    observed = snapshot or {'pending': [], 'queued': []}
    capacity = observed['pending'] == pending and observed['queued'] == queued
    fifth = at['dispatch']['i4'] < first
    positive = (at['end']['i0'] < at['start']['i4'] and
                any(at['end']['i0'] < when < at['get'][queued[0]] and names == pending
                    for when, names in wakes))
    counts = Counter(case['results'])
    return dict(early=early, positive=positive, completed=sum(counts.values()),
                workers=sum(case['workers'].values()), drivers=case['drivers'],
                fifth_admitted=fifth, pending=observed['pending'], queued=observed['queued'],
                capacity_wait=capacity, snapshot_seen=snapshot is not None,
                duplicate=duplicate or any(v > 1 for v in counts.values()),
                results_ok=counts == Counter(REQUESTS), over_budget=exceeded)


def verify(doc):
    try:
        require(type(doc) is dict and set(doc) == {'cases'})
        cases = doc['cases']
        require(type(cases) is list and len(cases) == 2)
        rows = [check_case(cases[0], False), check_case(cases[1], True)]
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError('incomplete split admission evidence') from exc
    report = {k: [row[k] for row in rows] for k in rows[0]}
    if any(report['over_budget']) or any(report['duplicate']) or not all(report['results_ok']):
        verdict = 'refuted'
    elif not all(report['snapshot_seen']):
        verdict = 'undetermined'
    elif report['early'] != [False, True]:
        verdict = 'refuted'
    elif (all(report['capacity_wait']) and all(report['positive'])
          and report['fifth_admitted'] == [True, False]):
        verdict = 'supported'
    else:
        verdict = 'undetermined'
    return dict(report, verdict=verdict)
