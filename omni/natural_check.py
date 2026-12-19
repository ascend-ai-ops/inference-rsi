"""Reconstruct the pre-registered natural-arrival comparison from raw events."""
from collections import Counter
import re
from statistics import median


IMAGES = 'qrsuv'
KEYS = IMAGES + 'w'
CHAIN = ('put', 'get', 'dispatch', 'start', 'done', 'publish', 'drain')
LOADS = {'224': 1, '7tiles': 7}
POOLS = {'image': 4, 'text': 1}


class Missing(ValueError):
    pass


class Violation(ValueError):
    pass


def require(condition, message='样本字段缺失或类型错误'):
    if not condition:
        raise Missing(message)


def digests(values, keys):
    require(type(values) is dict and set(values) == set(keys) and
            all(type(v) is str and re.fullmatch('[0-9a-f]{64}', v)
                for v in values.values()), '指纹或逐项摘要不完整')


def counts(values, expected):
    return (type(values) is dict and values == expected and
            all(type(x) is int for x in values.values()))


def measure(arm, name, binary, expected, tiles, previous):
    separate = name == 'b'
    require(arm['binary'] == binary and counts(arm['pools'], POOLS) and
            counts(arm['limits'], POOLS if separate else {'all': 5}) and
            type(arm['drivers']) is int and arm['drivers'] == (2 if separate else 1),
            '编译产物或调度对照配置不一致')
    require(type(arm['events']) is list)
    times = {k: {} for k in KEYS}
    puts = []
    active = inflight = 0
    for event in arm['events']:
        require(type(event) is list and len(event) == 4)
        action, lane, key, ns = event
        require(key in times and lane == ('text' if key == 'w' else 'image'),
                '任务或工作池不符')
        if action in ('start', 'done', 'publish') and action in times[key]:
            raise Violation('重复执行或发布')
        require(type(ns) is int and ns > previous, '事件时钟或两臂执行顺序不符')
        previous = ns
        step = len(times[key])
        require(step < len(CHAIN) and action == CHAIN[step], '任务事件缺失或乱序')
        times[key][action] = ns
        if action == 'put':
            puts.append(key)
        if key != 'w':
            active += (action == 'start') - (action == 'done')
            inflight += (action == 'put') - (action == 'publish')
            require(0 <= active <= min(inflight, 4), '图片并发与工作池不符')
        elif action == 'put':
            require(type(arm['active']) is int and arm['active'] == active and
                    type(arm['inflight']) is int and arm['inflight'] == inflight,
                    '文本入队时的在途信号缺失或不符')
    require(puts == list(KEYS) and all(len(row) == len(CHAIN) for row in times.values()),
            '到达顺序或事件不完整')
    digests(arm['outputs'], KEYS)
    calls = arm['calls']
    require(type(calls) is dict and set(calls) == set(IMAGES) and
            all(type(n) is int for n in calls.values()) and type(arm['guards']) is bool,
            '调用计数或边界检查缺失')
    errors = []
    if calls != dict.fromkeys(IMAGES, tiles):
        errors.append('调用次数')
    if arm['outputs'] != expected:
        errors.append('输出')
    if not arm['guards']:
        errors.append('写入越界')
    text = times['w']
    return dict(wait_ns=text['start'] - text['put'],
                result_ns=text['publish'] - text['put'],
                batch_ns=max(times[k]['publish'] for k in IMAGES) - times['q']['put'],
                early=text['publish'] < min(times[k]['done'] for k in IMAGES),
                active=arm['active'], inflight=arm['inflight'], errors=errors), previous


def summarize(rows):
    summary = {field: median(row[field] for row in rows)
               for field in ('wait_ns', 'result_ns', 'batch_ns')}
    summary['early'] = sum(row['early'] for row in rows)
    for field in ('active', 'inflight'):
        hist = Counter(str(row[field]) for row in rows)
        summary[field + '_hist'] = dict(hist)
        summary['zero_' + field] = hist['0']
    return summary


def score(arms):
    differences = [a['wait_ns'] - b['wait_ns'] for a, b in zip(arms['a'], arms['b'])]
    delta = median(differences)
    mad = median(abs(value - delta) for value in differences)
    wins = sum(value > 0 for value in differences)
    groups = []
    for i in range(5):
        part = differences[i * 10:(i + 1) * 10]
        groups.append(dict(group=i + 1, wins=sum(x > 0 for x in part), delta_ns=median(part)))
    errors = [dict(group=i // 10 + 1, index=i % 10 + 1, arm=name, errors=row['errors'])
              for name, rows in arms.items() for i, row in enumerate(rows) if row['errors']]
    return dict(wins=wins, delta_ns=delta, mad_ns=mad, groups=groups, errors=errors,
                passed=not errors and wins >= 40 and delta > 3 * mad,
                a=summarize(arms['a']), b=summarize(arms['b']))


def collect(doc):
    pins = doc['pins']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    loads = doc['loads']
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(rows) is list and len(rows) == 50 for rows in loads.values()),
            '两类负载均需完整保留 50 对')
    measured = {name: {'a': [], 'b': []} for name in LOADS}
    seen = set()
    previous = -1
    # The two workloads alternate by group. Each pair alternates the first arm.
    for group in range(1, 6):
        for name, tiles in LOADS.items():
            for index in range(1, 11):
                pair = loads[name][10 * (group - 1) + index - 1]
                order = 'AB' if index % 2 else 'BA'
                require(type(pair['group']) is int and pair['group'] == group and
                        type(pair['index']) is int and pair['index'] == index and
                        pair['order'] == order, '配对组序或交替顺序不符')
                digests(pair['inputs'], IMAGES)
                digests(pair['expected'], KEYS)
                for value in pair['inputs'].values():
                    require(value not in seen, '独立合成输入重复')
                    seen.add(value)
                for arm in order.lower():
                    row, previous = measure(pair[arm], arm, pins['binary'],
                                            pair['expected'], tiles, previous)
                    measured[name][arm].append(row)
    return {name: score(arms) for name, arms in measured.items()}


def verify(doc):
    try:
        loads = collect(doc)
    except Violation as exc:
        return dict(verdict='refuted', reason=str(exc), loads={})
    except Missing as exc:
        return dict(verdict='undetermined', reason=str(exc), loads={})
    except (KeyError, TypeError, IndexError):
        return dict(verdict='undetermined', reason='关键样本字段缺失或类型错误', loads={})
    failures = [name for name, stats in loads.items() if not stats['passed']]
    if failures:
        reason = '输出、调用次数或边界检查不符' if any(
            stats['errors'] for stats in loads.values()) else '等待缩短未达到预设门槛'
        return dict(verdict='refuted', reason='、'.join(failures) + ' 负载' + reason, loads=loads)
    return dict(verdict='supported', reason='本机两类合成负载均达到预设等待缩短门槛', loads=loads)
