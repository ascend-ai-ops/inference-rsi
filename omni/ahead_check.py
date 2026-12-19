"""Independently reconstruct the image admission 4 vs 5 trial from raw events."""
from statistics import median

from omni.natural_check import (
    CHAIN, IMAGES, KEYS, LOADS, POOLS, Missing, Violation, counts, digests,
    require, summarize,
)


def timeline(events, previous, limit):
    require(type(events) is list)
    times = {key: {} for key in KEYS}
    arrivals = []
    started = dispatched = 0
    for event in events:
        require(type(event) is list and len(event) == 4)
        action, lane, key, ns = event
        require(key in times and lane == ('text' if key == 'w' else 'image'),
                '工作池或任务不符')
        row = times[key]
        if action in ('start', 'done', 'publish') and action in row:
            raise Violation('重复执行或发布')
        require(type(ns) is int and ns > previous, '时钟或两臂执行顺序异常')
        previous = ns
        require(len(row) < len(CHAIN) and action == CHAIN[len(row)],
                '任务事件缺失或乱序')
        row[action] = ns
        if action == 'put':
            arrivals.append(key)
        if lane == 'image':
            # Completion precedes scheduler release. Do not impose worker FIFO.
            dispatched += (action == 'dispatch') - (action == 'done')
            started += (action == 'start') - (action == 'done')
            require(0 <= started <= dispatched <= limit and started <= POOLS['image'],
                    '在执行或已派发的图片超出预算')
    require(arrivals == list(KEYS) and all(len(row) == len(CHAIN) for row in times.values()),
            '入队顺序或事件总数异常')
    return times, previous


def measure(arm, name, binary, expected, tiles, previous):
    limit = 4 if name == 'a' else 5
    require(arm['binary'] == binary and counts(arm['pools'], POOLS) and
            counts(arm['limits'], {'image': limit, 'text': 1}) and
            type(arm['drivers']) is int and arm['drivers'] == 2,
            '编译产物、准入或线程配置不符')
    times, previous = timeline(arm['events'], previous, limit)
    images = [times[k] for k in IMAGES]
    text, fifth = times['w'], times['v']
    arrival = text['put']
    active = sum(row['start'] < arrival < row['done'] for row in images)
    inflight = sum(row['put'] < arrival < row['publish'] for row in images)
    require(type(arm['active']) is int and arm['active'] == active and
            type(arm['inflight']) is int and arm['inflight'] == inflight,
            '文本入队时在途数或执行数不符')
    digests(arm['outputs'], KEYS)
    calls = arm['calls']
    require(type(calls) is dict and set(calls) == set(IMAGES) and
            all(type(v) is int for v in calls.values()) and type(arm['guards']) is bool,
            '调用计数或边界检查缺失')
    errors = []
    if calls != dict.fromkeys(IMAGES, tiles):
        errors.append('调用次数')
    if arm['outputs'] != expected:
        errors.append('输出')
    if not arm['guards']:
        errors.append('写入越界')
    origin = times['q']['put']
    first_done = min(row['done'] for row in images)
    return dict(wait_ns=text['start'] - arrival, result_ns=text['publish'] - arrival,
                batch_ns=max(row['publish'] for row in images) - origin,
                active=active, inflight=inflight, early=text['publish'] < first_done,
                fifth_dispatch_ns=fifth['dispatch'] - origin,
                fifth_start_ns=fifth['start'] - origin, first_done_ns=first_done - origin,
                dispatch_early=fifth['dispatch'] < first_done,
                start_early=fifth['start'] < first_done, errors=errors), previous


def arm_summary(rows):
    result = summarize(rows)
    for key in ('fifth_dispatch_ns', 'fifth_start_ns', 'first_done_ns'):
        result[key] = median(row[key] for row in rows)
    for key in ('dispatch_early', 'start_early'):
        result[key] = sum(row[key] for row in rows)
    return result


def paired(rows):
    differences = [row['a']['batch_ns'] - row['b']['batch_ns'] for row in rows]
    delta = median(differences)
    return dict(wins=sum(x > 0 for x in differences), delta_ns=delta,
                mad_ns=median(abs(x - delta) for x in differences),
                a=arm_summary([row['a'] for row in rows]),
                b=arm_summary([row['b'] for row in rows]))


def score(rows):
    result = paired(rows)
    result['orders'] = {order: paired([row for row in rows if row['order'] == order])
                        for order in ('AB', 'BA')}
    result['errors'] = [
        dict(group=row['group'], index=row['index'], arm=arm, errors=row[arm]['errors'])
        for row in rows for arm in ('a', 'b') if row[arm]['errors']
    ]
    result['passed'] = (not result['errors'] and result['wins'] >= 40 and
                        result['delta_ns'] > 3 * result['mad_ns'] and
                        result['b']['wait_ns'] <= result['a']['wait_ns'])
    return result


def collect(doc):
    pins, loads = doc['pins'], doc['loads']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(rows) is list and len(rows) == 50 for rows in loads.values()),
            '两类负载均须保留完整 50 对')
    measured = {name: [] for name in LOADS}
    seen = set()
    previous = -1
    for group in range(1, 6):
        for load, tiles in LOADS.items():
            for index in range(1, 11):
                pair = loads[load][10 * (group - 1) + index - 1]
                order = 'AB' if index % 2 else 'BA'
                require(type(pair['group']) is int and pair['group'] == group and
                        type(pair['index']) is int and pair['index'] == index and
                        pair['order'] == order, '配对组序或交替顺序不符')
                digests(pair['inputs'], IMAGES)
                digests(pair['expected'], KEYS)
                for digest in pair['inputs'].values():
                    require(digest not in seen, '独立合成输入重复')
                    seen.add(digest)
                row = dict(group=group, index=index, order=order)
                for arm in order.lower():
                    row[arm], previous = measure(pair[arm], arm, pins['binary'],
                                                 pair['expected'], tiles, previous)
                measured[load].append(row)
    return {load: score(rows) for load, rows in measured.items()}


def verify(doc):
    try:
        loads = collect(doc)
    except Violation as exc:
        return dict(verdict='refuted', reason=str(exc), loads={})
    except Missing as exc:
        return dict(verdict='undetermined', reason=str(exc), loads={})
    except (KeyError, IndexError, TypeError):
        return dict(verdict='undetermined', reason='关键字段缺失或类型异常', loads={})
    failures = []
    for load, stats in loads.items():
        reasons = []
        if stats['errors']:
            reasons.append('输出、次数或写入边界异常')
        if stats['wins'] < 40:
            reasons.append('整批缩短不足40对')
        if stats['delta_ns'] <= 3 * stats['mad_ns']:
            reasons.append('整批差中位数未超过三倍MAD')
        if stats['b']['wait_ns'] > stats['a']['wait_ns']:
            reasons.append('文本等待中位数增加')
        if reasons:
            failures.append(load + ' ' + '、'.join(reasons))
    if failures:
        return dict(verdict='refuted', reason='。'.join(failures), loads=loads)
    return dict(verdict='supported', reason='本机两类合成负载均满足整批和文本联合判据',
                loads=loads)
