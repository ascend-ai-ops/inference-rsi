"""Independently check per-image Python/C crossings and paired batch latency."""
from omni import ahead_check, defer_check
from omni.natural_check import IMAGES, KEYS, LOADS, Missing, Violation, digests, require


def measure(arm, label, binary, expected, tiles, previous):
    previous = defer_check.advance(arm['reset'], previous)
    # The admission budget is four images for both implementations.
    metrics, previous = ahead_check.measure(arm, 'a', binary, expected, tiles, previous)
    previous = defer_check.advance(arm['check'], previous)
    foreign = arm['foreign']
    require(type(foreign) is dict and set(foreign) == set(IMAGES) and
            all(type(n) is int for n in foreign.values()), '逐图跨语言调用计数不完整')
    combined = label == 'b' and tiles > 1
    if foreign != dict.fromkeys(IMAGES, 1 if combined else tiles):
        metrics['errors'].append('跨语言调用次数')
    clocks = {(key, action): ns for action, lane, key, ns in arm['events'] if lane == 'image'}
    metrics['startup_ns'] = min(clocks[k, 'start'] for k in IMAGES) - clocks['q', 'put']
    build = arm['build']
    require(type(build) is dict and set(build) == (set(IMAGES) if combined else set()),
            '描述符构建记录与执行路径不符')
    for key, stamps in build.items():
        require(type(stamps) is list and len(stamps) == 3 and
                all(type(ns) is int for ns in stamps), '描述符构建或调用时点不完整')
        begin, invoke, returned = stamps
        require(clocks[key, 'start'] < begin < invoke < returned < clocks[key, 'done'],
                '描述符构建与调用未完整落在该图计算区间')
    return metrics, previous


def score(measured):
    stats = ahead_check.score(measured)
    stats['passed'] = stats['passed'] and all(order['wins'] >= 20 for order in stats['orders'].values())
    stats['rows'] = [[row[label][key] for key in ('batch_ns', 'wait_ns', 'startup_ns')
                      for label in ('a', 'b')] for row in measured]
    return stats


def collect(doc):
    pins, loads = doc['pins'], doc['loads']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(items) is list and len(items) == 50 for items in loads.values()),
            '两种负载均须完整保留50对')
    previous = -1
    seen = set()
    measured = {name: [] for name in LOADS}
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
                    require(digest not in seen, '独立合成图片摘要重复')
                    seen.add(digest)
                arms = {label: pair[label] for label in ('a', 'b')}
                defer_check.verify_layout({'C': arms, 'D': arms}, load)
                row = dict(group=group, index=index, order=order)
                for label in order.lower():
                    row[label], previous = measure(arms[label], label, pins['binary'],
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
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return dict(verdict='undetermined', reason='原始时序或调用证据缺失或异常', loads={})
    failures = [load + ' 输出、保护区或调用次数异常'
                for load, stats in loads.items() if stats['errors']]
    primary = loads['7tiles']
    if primary['wins'] < 40:
        failures.append('七图块整批缩短不足40对')
    for order, summary in primary['orders'].items():
        if summary['wins'] < 20:
            failures.append('七图块 ' + order + ' 整批缩短不足20对')
    if primary['delta_ns'] <= 3 * primary['mad_ns']:
        failures.append('七图块整批差中位数未超过三倍MAD')
    if primary['b']['wait_ns'] > primary['a']['wait_ns']:
        failures.append('七图块文本等待中位数增加')
    if failures:
        return dict(verdict='refuted', reason='，'.join(failures), loads=loads)
    return dict(verdict='supported', reason='本机七图块合并调用满足整批、顺序和文本联合判据',
                loads=loads)
