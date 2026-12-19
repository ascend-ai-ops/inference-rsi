"""Replay logical cancellation, worker retirement and output conservation."""
from collections import defaultdict

if __package__:
    from .queued_cancel_check import HELD, KEYS, LIMITS, Violation, require, snapshot
else:
    from queued_cancel_check import HELD, KEYS, LIMITS, Violation, require, snapshot


TASK = ('route', 'put', 'get', 'dispatch', 'start', 'done', 'publish', 'retire', 'drain')
MARKERS = {'before': 'v', 'after': 'v', 'abort': 'q', 'freed': 'q', 'release': HELD}
MISSING = (KeyError, TypeError, AttributeError, IndexError, ValueError)


def state(s, workers, phase):
    extra = ('active', 'running', 'aborted_running')
    bare = {k: v for k, v in s.items() if k not in extra}
    original = snapshot(bare, queued=True)
    require(type(s['active']) is dict and type(s['running']) is list)
    require(all(type(x) is int and x > 0 for x in s['active'].values()))
    require(type(s['aborted_running']) is bool)
    expected = {k: workers[k] for k in HELD}
    if s['active'] != expected:
        return False
    if phase == 'held':
        return original and s['running'] == list(HELD) and not s['aborted_running']
    queued = phase == 'freed'
    return (s['aborted_running'] and s['running'] == list('rsu') and
            bare == dict(pending=list('rsu' if queued else 'rsuv'),
                         queued=['v'] if queued else [], counts={'v': 1} if queued else {},
                         claims={}, aborts=[], speculative=[], cancelled=1, outputs=0))


def replay(arm, cancel):
    require(arm['joined'] is True and arm['limits'] == LIMITS)
    require(all(type(n) is int for n in arm['limits'].values()))
    workers = arm['workers']
    require(type(workers) is dict and set(workers) == set(KEYS))
    require(all(type(t) is int and t > 0 for t in workers.values()))
    occupied = {workers[k] for k in HELD}
    require(len(occupied) == 4 and state(arm['before'], workers, 'held'))
    events = arm['events']
    require(type(events) is list)
    at = defaultdict(list)
    for i, row in enumerate(events):
        require(type(row) is list and len(row) == 3)
        action, lane, key = row
        require(type(key) is str and key in list(KEYS))
        require(lane == ('text' if key in 'wy' else 'image'))
        require(action in TASK or key in MARKERS[action])
        at[action, key].append(i)

    def when(action, key):
        require(len(at[action, key]) == 1)
        return at[action, key][0]

    def order(*steps):
        positions = [when(*step) for step in steps]
        require(all(a < b for a, b in zip(positions, positions[1:])))

    for k, nxt in zip(HELD, HELD[1:]+'v'):
        order(('route', k), ('put', k), ('get', k), ('dispatch', k))
        require(at['start', k] and when('dispatch', k) < at['start', k][0] < when('route', nxt))
    order(('route', 'v'), ('put', 'v'), ('before', 'v'), ('after', 'v'), ('route', 'w'))
    if cancel:
        order(('before', 'v'), ('abort', 'q'), ('freed', 'q'), ('after', 'v'))
        freed = state(arm['freed'], workers, 'freed')
        after = state(arm['after'], workers, 'admitted')
        if not freed or not after:
            raise Violation('取消后逻辑名额或运行线程状态不符合预期')
        if at['publish', 'q'] or at['drain', 'q']:
            raise Violation('已取消的首图仍有结果')
    else:
        require('freed' not in arm and not at['abort', 'q'] and not at['freed', 'q'])
        require(state(arm['after'], workers, 'held'))

    if any(len(at[step, k]) > 1 for k in KEYS for step in ('start','done','publish','retire','drain')):
        raise Violation('执行、回调或结果重复')
    released = when('release', 'q')
    if when('publish', 'w') >= released or when('done', 'w') >= released:
        raise Violation('短文本未在首图放行前完成并发布')
    dispatched = when('dispatch', 'v')
    if cancel:
        if dispatched >= released:
            raise Violation('第五图未在首图放行前派发')
        order(('freed', 'q'), ('get', 'v'), ('dispatch', 'v'), ('after', 'v'))
    else:
        order(('done', 'q'), ('get', 'v'), ('dispatch', 'v'))
    if when('start','v') <= max(when('retire','q'), when('done','q'), released):
        raise Violation('首图线程尚未释放时第五图已经启动')
    if (workers['v'] != workers['q'] or workers['x'] != workers['q'] or
            workers['w'] != workers['y'] or workers['w'] in occupied):
        raise Violation('工作线程复用或图文隔离不符合预期')
    require(type(arm['final']) is dict and set(arm['final']) == set(LIMITS))
    if not all([snapshot(arm['final'][lane]) for lane in LIMITS]):
        raise Violation('排空后仍有取消记录、调度占用或结果残留')
    for k in KEYS:
        order(*[(step,k) for step in TASK if not (cancel and k == 'q' and step in ('publish','drain'))])
    for k in HELD:
        order(('start', k), ('release', k), ('done', k))
    order(('publish', 'w'), ('release', 'q'), ('publish', 'v'), ('route', 'x'),
          ('publish', 'x'), ('route', 'y'), ('publish', 'y'),
          ('release', 'r'), ('release', 's'), ('release', 'u'))
    require(max(i for i,e in enumerate(events) if e[0] != 'drain') <
            min(i for i,e in enumerate(events) if e[0] == 'drain'))
    for lane in LIMITS:
        results = [k for step,l,k in events if step == 'publish' and l == lane]
        require(results == [k for step,l,k in events if step == 'drain' and l == lane])
    return dict(executed=8, retired=8, published=8-int(cancel), drained=8-int(cancel),
                fifth_dispatched_before_release=dispatched < released, first_published=not cancel,
                first_still_running=True, fifth_started_after_retire=True, text_before_release=True,
                image_workers=len(occupied), probes_completed=True, reclaimed=True)


def verify(trace):
    result = dict(verdict='undetermined', reason='对照异常或必要证据不足', control=None, candidate=None)
    try:
        result['control'] = replay(trace['control'], False)
    except (Violation, *MISSING):
        return result
    try:
        result['candidate'] = replay(trace['candidate'], True)
    except Violation as exc:
        result.update(verdict='refuted', reason=str(exc))
    except MISSING:
        result.update(reason='候选组锁内状态、事件或排空证据不完整')
    else:
        result.update(verdict='supported', reason='取消释放逻辑名额，第五图提前派发并在首图回调返回后启动，取消状态已回收')
    return result
