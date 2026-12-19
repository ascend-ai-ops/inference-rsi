"""Independent event and argument checks for early versus late cancellation."""
from collections import defaultdict
import re

if __package__:
    from .queued_cancel_check import LIMITS, Violation, require, snapshot
else:
    from queued_cancel_check import LIMITS, Violation, require, snapshot


IMAGES = 'qrsuv'
KEYS = IMAGES + 'w'
LIVE = 'suvw'
CANCEL = 'qr'
COMMON = ('route', 'put', 'get', 'dispatch', 'start', 'done', 'publish', 'retire', 'drain')
IMAGE = ('load', 'prompt', 'guard', 'skip', 'call', 'return')
SPECIAL = {'before': CANCEL, 'abort': CANCEL, 'after': CANCEL, 'release': 'qrsu'}
MISSING = (ValueError, KeyError, IndexError, TypeError, AttributeError)


def digest(value):
    require(type(value) is str and re.fullmatch('[0-9a-f]{64}', value))


def replay(arm, guarded):
    require(arm['joined'] is True and arm['limits'] == LIMITS)
    require(all(type(x) is int for x in arm['limits'].values()))
    workers = arm['workers']
    require(type(workers) is dict and set(workers) == set(KEYS))
    require(all(type(v) is int and v > 0 for v in workers.values()))
    require(len({workers[k] for k in 'qrsuw'}) == 5)
    require(type(arm['ownership']) is dict and set(arm['ownership']) == set(CANCEL))
    for flags in arm['ownership'].values():
        require(type(flags) is list and len(flags) == 4 and all(v is True for v in flags))
    checks = arm['checks']
    require(type(checks) is dict and set(checks) == (set(IMAGES) if guarded else set()))
    calls, results = arm['calls'], arm['results']
    require(type(calls) is dict and set(calls) == set(IMAGES))
    require(type(results) is dict)
    for values in calls.values():
        require(type(values) is list)
        for value in values:
            digest(value)
    for value in results.values():
        digest(value)
    require(type(arm['final']) is dict and set(arm['final']) == set(LIMITS))
    clean = all([snapshot(arm['final'][lane]) for lane in LIMITS])

    events = arm['events']
    require(type(events) is list)
    at = defaultdict(list)
    for i, row in enumerate(events):
        require(type(row) is list and len(row) == 3)
        action, lane, key = row
        require(type(key) is str and len(key) == 1 and key in KEYS)
        require(lane == ('text' if key == 'w' else 'image'))
        require(action in COMMON or (action in IMAGE and key in IMAGES)
                or (action in SPECIAL and key in SPECIAL[action]))
        at[action, key].append(i)

    def when(action, key):
        require(len(at[action, key]) == 1)
        return at[action, key][0]

    def order(*pairs):
        indices = [when(*p) for p in pairs]
        require(all(a < b for a, b in zip(indices, indices[1:])))

    if any(k in results or at['publish', k] or at['drain', k] for k in CANCEL):
        raise Violation('已取消请求仍发布或返回结果')
    if not clean:
        raise Violation('结束后调度占用、结果或取消记录残留')
    if any(len(at[event, k]) > 1 for k in KEYS for event in COMMON + IMAGE):
        raise Violation('任务执行、检查、调用或结果事件重复')
    for k in IMAGES:
        skip = guarded and k == 'q'
        if skip and (calls[k] or at['call', k] or at['return', k]):
            raise Violation('候选早取消后仍进入处理器')
        if not skip and (at['skip', k] or len(calls[k]) != 1):
            raise Violation('晚取消或其他应执行图像的处理器调用次数异常')
    require(set(results) == set(LIVE))
    if guarded:
        require(checks == {k: ('aborted' if k == 'q' else 'pending') for k in IMAGES})
    else:
        require(not any(at['guard', k] for k in IMAGES))
    if workers['v'] != workers['q'] or when('retire', 'q') >= when('start', 'v'):
        raise Violation('后继图未在首图回调返回后复用原工作线程')

    # Validate the protocol independently of the candidate's call-count report.
    for k in KEYS:
        path = ['route', 'put', 'get', 'dispatch', 'start']
        if k in IMAGES:
            path.extend(['load', 'prompt'])
            if k in 'qsu':
                path.append('release')
            if guarded:
                path.append('guard')
            if guarded and k == 'q':
                path.append('skip')
            else:
                path.append('call')
                if k == 'r':
                    path.append('release')
                path.append('return')
        path.append('done')
        path.extend(['publish', 'retire', 'drain'] if k in LIVE else ['retire'])
        order(*[(event, k) for event in path])

    order(('prompt', 'q'), ('route', 'r'), ('call', 'r'), ('route', 's'),
          ('prompt', 's'), ('route', 'u'), ('prompt', 'u'), ('route', 'v'),
          ('put', 'v'), ('before', 'q'), ('abort', 'q'), ('after', 'q'),
          ('before', 'r'), ('abort', 'r'), ('after', 'r'), ('release', 'q'))
    order(('abort', 'q'), ('get', 'v'), ('dispatch', 'v'), ('before', 'r'))
    order(('retire', 'v'), ('route', 'w'), ('retire', 'w'), ('release', 'r'),
          ('retire', 'r'), ('release', 's'), ('retire', 's'), ('release', 'u'))
    require(max(when('retire', k) for k in KEYS) < min(when('drain', k) for k in LIVE))
    for lane in LIMITS:
        published = [k for event,l,k in events if l == lane and event == 'publish']
        require(published == [k for event,l,k in events if l == lane and event == 'drain'])
    return dict(early_calls=len(calls['q']), late_calls=len(calls['r']),
                normal_calls=sum(len(calls[k]) for k in 'suv'), checks=len(checks),
                skipped=len(at['skip','q']), published=len(results), drained=len(LIVE),
                retired=len(KEYS), worker_reused=True, reclaimed=clean)


def verify(trace):
    result = dict(verdict='undetermined', reason='归属、参数或完整事件证据不足',
                  control=None, candidate=None)
    try:
        for name in ('control', 'candidate'):
            result[name] = replay(trace[name], name == 'candidate')
        before, after = trace['control'], trace['candidate']
        require(all(before['calls'][k] == before['calls']['q'] for k in IMAGES))
        if any(before['calls'][k] != after['calls'][k] for k in 'rsuv'):
            raise Violation('正常或晚取消图像的处理器入参摘要改变')
        if before['results'] != after['results']:
            raise Violation('未取消请求的结果摘要改变')
    except Violation as exc:
        result.update(verdict='refuted', reason=str(exc))
    except MISSING:
        return result
    else:
        result.update(verdict='supported', reason='早取消跳过一次调用，晚取消仍执行，正常入参和结果一致且状态清零')
    return result
