"""Score execution position independently of the two labels in a matched A/A run."""
from statistics import median

from omni.ahead_check import arm_summary, measure
from omni.natural_check import IMAGES, KEYS, LOADS, Missing, Violation, digests, require


def position_stats(rows):
    differences = [row['second']['batch_ns'] - row['first']['batch_ns'] for row in rows]
    return dict(wins=sum(x > 0 for x in differences), delta_ns=median(differences))


def score(rows):
    stats = position_stats(rows)
    stats['orders'] = {order: position_stats([row for row in rows if row['order'] == order])
                       for order in ('AB', 'BA')}
    stats['text_wins'] = sum(row['first']['wait_ns'] < row['second']['wait_ns'] for row in rows)
    stats['label_wins'] = sum(row['a']['batch_ns'] < row['b']['batch_ns'] for row in rows)
    for name in ('a', 'b', 'first', 'second'):
        stats[name] = arm_summary([row[name] for row in rows])
    stats['errors'] = [
        dict(group=row['group'], index=row['index'], arm=arm, errors=row[arm]['errors'])
        for row in rows for arm in ('a', 'b') if row[arm]['errors']
    ]
    return stats


def collect(doc):
    pins, loads = doc['pins'], doc['loads']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(rows) is list and len(rows) == 50 for rows in loads.values()),
            '两类负载均须保留完整 50 对')
    measured = {load: [] for load in LOADS}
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
                # Both labels use the four-image budget. The clock must confirm
                # the specified order across both labels, loads and groups.
                for label, position in zip(order.lower(), ('first', 'second')):
                    metrics, previous = measure(pair[label], 'a', pins['binary'],
                                                pair['expected'], tiles, previous)
                    row[label] = row[position] = metrics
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
    failures = [load + ' 输出、次数或写入边界异常'
                for load, stats in loads.items() if stats['errors']]
    primary = loads['7tiles']
    if primary['wins'] < 40:
        failures.append('七图块先执行侧整批更短不足40对')
    for order, stats in primary['orders'].items():
        if stats['wins'] < 20:
            failures.append('七图块 ' + order + ' 顺序先执行侧整批更短不足20对')
    if primary['delta_ns'] <= 0:
        failures.append('七图块后减先整批差中位数未大于零')
    if failures:
        return dict(verdict='refuted', reason='。'.join(failures), loads=loads)
    return dict(verdict='supported', reason='本机七图块同配置对照达到预设执行位置效应判据',
                loads=loads)
