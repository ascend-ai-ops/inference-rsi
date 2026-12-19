"""Verify admission evidence by event order, without interpreting elapsed time."""

IMAGES = ['i0', 'i1', 'i2', 'i3']
REQUESTS = IMAGES + ['t']
POOLS = ({'shared': 5}, {'image': 4, 'text': 1})
STEPS = ('enq', 'get', 'dispatch', 'route', 'start', 'end', 'out')


def require(condition):
    if not condition:
        raise ValueError('invalid scheduler admission evidence')


def check_case(case, pools):
    require(type(case) is dict and set(case) == {'pools', 'limit', 'events'})
    require(type(case['limit']) is int and case['limit'] == 4)
    require(case['pools'] == pools and all(type(n) is int for n in case['pools'].values()))
    require(type(case['events']) is list)
    text_pool = 'shared' if 'shared' in pools else 'text'
    image_pool = 'shared' if 'shared' in pools else 'image'
    at = {step: {} for step in (*STEPS, 'release')}
    idle = blocked = waiting = None
    image_wakes = []
    for index, event in enumerate(case['events']):
        require(type(event) is list and len(event) == 2)
        kind, detail = event
        if kind == 'idle':
            require(idle is None and detail == text_pool)
            require(set(at['start']) == set(IMAGES) and not at['release'])
            require('t' not in at['enq'])
            idle = index
        elif kind == 'wait':
            require(waiting is None and type(detail) is list and len(detail) == 4)
            # An ended task may still be waiting for its completion callback.
            # An unfinished task cannot have left the in-flight dictionary.
            require(detail == [key for key in at['route'] if key in detail])
            require(set(at['route']) - set(at['end']) <= set(detail))
            waiting = detail
        elif kind == 'wake':
            require(waiting is not None and detail is None)
            if waiting == IMAGES:
                image_wakes.append(index)
            waiting = None
        elif kind == 'blocked':
            require(blocked is None and waiting == IMAGES and detail == IMAGES)
            require('t' in at['enq'] and 't' not in at['get'] and not at['release'])
            require(set(at['start']) == set(IMAGES) and not at['end'])
            blocked = index
        else:
            require(kind in at)
            if kind in ('get', 'dispatch', 'route'):
                require(waiting is None)
            if kind == 'route':
                require(type(detail) is list and len(detail) == 2)
                key, executor = detail
                require(executor == (text_pool if key == 't' else image_pool))
            else:
                key = detail
            require(key in REQUESTS and key not in at[kind])
            if kind == 'release':
                require(key in IMAGES and key in at['start'] and key not in at['end'])
            elif kind != 'enq':
                require(key in at[STEPS[STEPS.index(kind) - 1]])
                if kind == 'end' and key in IMAGES:
                    require(key in at['release'])
            at[kind][key] = index

    require(waiting is None and idle is not None)
    for step in STEPS:
        require(set(at[step]) == set(REQUESTS))
    for step in ('enq', 'get', 'dispatch', 'route'):
        require(list(at[step]) == REQUESTS)
    require(list(at['release']) == IMAGES)
    first = at['release']['i0']
    require(at['enq']['t'] < first and at['end']['t'] < at['release']['i1'])
    early = at['start']['t'] < first
    # Count only a wake from a four-image wait before the scheduler gets
    # the text request. A later wait including text cannot prove admission.
    positive = any(at['end']['i0'] < wake < at['get']['t'] for wake in image_wakes)
    return blocked is not None, early, positive, len(at['out'])


def verify(doc):
    """Check both equal-budget routes. Only the split route can falsify the claim."""
    try:
        require(type(doc) is dict and set(doc) == {'cases'})
        cases = doc['cases']
        require(type(cases) is list and len(cases) == 2)
        rows = [check_case(case, pools) for case, pools in zip(cases, POOLS)]
    except (TypeError, AttributeError, KeyError, IndexError) as exc:
        raise ValueError('incomplete scheduler admission evidence') from exc
    blocked, early, positive, completed = (list(column) for column in zip(*rows))
    if early[1]:
        verdict = 'refuted'
    elif all(blocked) and all(positive):
        verdict = 'supported'
    else:
        verdict = 'undetermined'
    return dict(verdict=verdict, blocked=blocked, early=early,
                positive=positive, completed=completed)
