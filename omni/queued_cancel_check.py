"""Replay the bounded two-lane cancellation protocol, without inferring from waits."""
from collections import defaultdict


HELD = 'qrsu'
KEYS = HELD + 'vwxy'
LIMITS = {'image': 4, 'text': 1}
CHAIN = ('route', 'put', 'get', 'dispatch', 'start', 'done', 'publish', 'drain')
SPECIAL = ('before', 'abort', 'after', 'drop', 'release')


class Violation(Exception):
    pass


def require(ok):
    if not ok:
        raise ValueError('incomplete protocol')


def snapshot(s, queued=False, aborted=False):
    expected = dict(pending=list(HELD) if queued else [], queued=['v'] if queued else [],
                    counts={'v': 1} if queued else {}, claims={}, aborts=['v'] if aborted else [],
                    speculative=[], cancelled=0, outputs=0)
    require(type(s) is dict and set(s) == set(expected))
    for key in ('pending', 'queued', 'aborts', 'speculative'):
        require(type(s[key]) is list and all(type(k) is str for k in s[key]))
    for key in ('claims', 'counts'):
        require(type(s[key]) is dict and all(type(k) is str and type(v) is int and v >= 0
                                             for k, v in s[key].items()))
    for key in ('cancelled', 'outputs'):
        require(type(s[key]) is int and s[key] >= 0)
    return s == expected


def replay(arm, cancel):
    require(arm['joined'] is True and arm['limits'] == LIMITS)
    require(all(type(v) is int for v in arm['limits'].values()))
    require(snapshot(arm['before'], True))
    require(type(arm['events']) is list)
    at = defaultdict(list)
    for pos, event in enumerate(arm['events']):
        require(type(event) is list and len(event) == 3)
        step, lane, key = event
        require(step in CHAIN + SPECIAL and type(key) is str and key in list(KEYS))
        require(lane == ('text' if key in 'wy' else 'image'))
        if step in ('before', 'after', 'abort'):
            require(key == 'v')
        if step == 'release':
            require(key in HELD)
        at[step, key].append(pos)

    def when(step, key):
        values = at[step, key]
        require(len(values) == 1)
        return values[0]

    def ordered(*pairs):
        seq = [when(*p) for p in pairs]
        require(seq == sorted(seq))

    # Establish the queue state at the intervention before interpreting failures.
    for a, b in zip(HELD, HELD[1:]+'v'):
        ordered(('route', a), ('put', a), ('get', a), ('dispatch', a))
        require(at['start', a] and when('dispatch', a) < at['start', a][0] < when('route', b))
    ordered(('route', 'v'), ('put', 'v'), ('before', 'v'), ('after', 'v'), ('route', 'w'))
    if cancel:
        ordered(('before', 'v'), ('abort', 'v'), ('after', 'v'))
    else:
        require(not at['abort', 'v'])
    require(all(i > when('after', 'v') for i in at['get', 'v']))
    require(snapshot(arm['after'], True, cancel))
    if cancel and any(at[step, 'v'] for step in ('dispatch', 'start', 'done', 'publish', 'drain')):
        raise Violation('第五图取消后仍有派发、执行或结果')
    live = KEYS.replace('v', '') if cancel else KEYS
    if any(at['drop', k] for k in live):
        raise Violation('正常任务被误取消')
    if any(len(at[step, k]) > 1 for k in live for step in ('start', 'done', 'publish', 'drain')):
        raise Violation('正常任务发生重复执行或重复结果')
    if when('publish', 'w') > when('release', 'q'):
        raise Violation('短文本未在首图放行前发布')
    require(type(arm['final']) is dict and set(arm['final']) == set(LIMITS))
    if not all([snapshot(arm['final'][k]) for k in LIMITS]):
        raise Violation('结束后仍有调度占用、取消记录或未取结果')

    for key in live:
        ordered(*[(step, key) for step in CHAIN])
    for key in HELD:
        ordered(('start', key), ('release', key), ('done', key))
    ordered(('put', 'w'), ('publish', 'w'), ('route', 'x'), ('put', 'x'),
            ('release', 'q'), ('done', 'q'), ('get', 'v'))
    if cancel:
        ordered(('get', 'v'), ('drop', 'v'), ('get', 'x'))
    else:
        ordered(('done', 'v'), ('get', 'x'))
    ordered(('publish', 'x'), ('route', 'y'), ('publish', 'y'),
            ('release', 'r'), ('release', 's'), ('release', 'u'))
    require(max(i for i,e in enumerate(arm['events']) if e[0] != 'drain')
            < min(when('drain', k) for k in live))
    for lane in LIMITS:
        results = [k for step,l,k in arm['events'] if l == lane and step == 'publish']
        require(results == [k for step,l,k in arm['events'] if l == lane and step == 'drain'])
    return dict(executed=len(live), published=len(live), drained=len(live),
                fifth_dropped=cancel, text_before_release=True, probes_completed=True,
                reclaimed=True)


def verify(trace):
    invalid = (ValueError, TypeError, KeyError, IndexError, AttributeError)
    try:
        control = replay(trace['control'], False)
    except (Violation, *invalid):
        return dict(verdict='undetermined', reason='对照组异常或必要事件不足')
    try:
        candidate = replay(trace['candidate'], True)
    except Violation as exc:
        return dict(verdict='refuted', reason=str(exc), control=control)
    except invalid:
        return dict(verdict='undetermined', reason='候选组排队、取消或排空证据不足', control=control)
    return dict(verdict='supported', reason='第五图出队后确认取消，文本提前发布，后继任务完成且两队列清空',
                control=control, candidate=candidate)
