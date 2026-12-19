"""Synthetic single-server FIFO. Time is simulated, in integer nanoseconds."""
import argparse
import json
from pathlib import Path

MS = 1_000_000
SERVICE = 8 * MS
PERIODS = 1000
PATTERNS = {'alternating': [4*MS, 16*MS] * 8,
            'clustered': [4*MS] * 8 + [16*MS] * 8}
LIMITS = ('单服务台、固定服务时长、合成周期序列。空队列在零时刻接收一个不计分的起始请求，'
          '之后连续处理全部间隔。P95 取等待时间升序的第 ⌈0.95n⌉ 项。'
          '只回答这两种排列的排队问题，未测四线程、TTFT、鲲鹏或昇腾。')


def simulate(pattern, periods, service):
    if (not pattern or type(periods) is not int or periods < 1
            or any(type(t) is not int or t <= 0 for t in [*pattern, service])):
        raise ValueError('positive integer intervals and service required')
    backlog = 0
    waits = []
    for _ in range(periods):
        for gap in pattern:
            backlog = max(0, backlog + service - gap)
            waits.append(backlog)
    rank = (95 * len(waits) + 99) // 100
    return dict(pattern_ns=pattern, wait_ns=waits, p95_ns=sorted(waits)[rank-1])


def run(out):
    groups = {name: simulate(pattern, PERIODS, SERVICE) for name, pattern in PATTERNS.items()}
    doc = dict(service_ns=SERVICE, initial_wait_ns=0, include_anchor=False, periods=PERIODS,
               groups=groups, quantile='nearest-rank')
    out.mkdir(parents=True, exist_ok=True)
    (out / 'fifo.json').write_text(json.dumps(doc, separators=(',', ':')))
    (out / 'result.json').write_text(json.dumps(dict(
        decision='已模拟两种到达顺序，等待时间以逐请求复算为准。', limits=LIMITS,
        next='混跑复测需固定到达次序并记录实际派发间隔。先用已有四线程记录拆分等待空闲、线程交接与后续调度。'),
        ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out)
