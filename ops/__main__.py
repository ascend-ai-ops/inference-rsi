"""Run from the inference-rsi root with python3 -m ops."""
import argparse
import json
from pathlib import Path
import sys

import cycle
import loop
import report
from . import attempts, contract, parity, pipeline, placement, rehearsal, rollout, scenarios, schedule, series, summary


def main():
    parser = argparse.ArgumentParser(description='本地推理服务评估与 RSI 证据回放')
    commands = parser.add_subparsers(dest='action', required=True)
    evaluate = commands.add_parser('evaluate', help='离线评估规范化的同机对照')
    evaluate.add_argument('file', type=Path)
    evaluate.add_argument('--policy', type=Path, default=summary.POLICY)
    demo = commands.add_parser('demo', help='离线联调流式协议、资源与复核')
    demo.add_argument('--fixture', action='store_true', help='输出合成输入用于复算')
    demo.add_argument('--holdout', action='store_true', help='输出独立留出合成输入')
    demo.add_argument('--window', type=int, help='合成留出窗口编号，从 1 开始')
    demo.add_argument('--engine', choices=('vllm', 'sglang'), help='选择合成输入的流式格式')
    demo.add_argument('--short-gap-ns', type=int, help='混跑第二轮候选短文本的两段间隔，单位纳秒')
    demo.add_argument('--requests', action='store_true', help='只生成留出请求清单，供采集前登记')
    register = commands.add_parser('register', help='将预定窗口按顺序写入新的复测策略')
    register.add_argument('--policy', type=Path, default=summary.POLICY)
    register.add_argument('--window', type=Path, required=True, action='append', help='每个窗口的输入清单')
    register.add_argument('--track-attempts', action='store_true', help='多窗口复核时要求每次采集的登记记录')
    attempt = commands.add_parser('attempt', help='登记一次采集开始或结果，输出新快照')
    attempt.add_argument('--policy', type=Path, required=True)
    attempt.add_argument('--parity', type=Path, required=True)
    attempt.add_argument('--previous', type=Path, help='上一步的快照，首次开始时省略')
    step = attempt.add_mutually_exclusive_group(required=True)
    step.add_argument('--begin', type=int, help='采集前登记计划窗口序号')
    step.add_argument('--record', type=Path, nargs=2, metavar=('LEFT', 'RIGHT'))
    step.add_argument('--failed', choices=attempts.FAILURES)
    attempt.add_argument('--completed', nargs=2, metavar=('SIDE', 'FILE'),
                         help='配合 --failed 登记已完成的 left 或 right 侧记录')
    engines = commands.add_parser('parity', help='复算两份独立记录，逐请求核对跨引擎一致性')
    engines.add_argument('left', type=Path)
    engines.add_argument('right', type=Path)
    engines.add_argument('--left-review', type=Path, required=True)
    engines.add_argument('--right-review', type=Path, required=True)
    engines.add_argument('--policy', type=Path, default=summary.POLICY)
    engines.add_argument('--verify', type=Path, help='复算保存的跨引擎结论')
    joint = commands.add_parser('rehearse', help='联合复算两引擎的首轮、留出与回退演练')
    audit = commands.add_parser('series', help='逐窗复算并核对跨窗口样本、到达时间和资源')
    for command in (joint, audit):
        command.add_argument('--initial', type=Path, nargs=2, metavar=('LEFT', 'RIGHT'), required=True)
        command.add_argument('--parity', type=Path, required=True, help='已冻结的首轮跨引擎记录')
        command.add_argument('--policy', type=Path, default=summary.POLICY)
        command.add_argument('--verify', type=Path, help='复算保存的结果')
    joint.add_argument('--holdout', type=Path, nargs=2, metavar=('LEFT', 'RIGHT'), required=True)
    audit.add_argument('--holdout', type=Path, nargs=2, metavar=('LEFT', 'RIGHT'), default=[],
                       action='append', help='每次成功采集提供一对文件，按采集顺序重复指定')
    audit.add_argument('--partial', nargs=2, metavar=('INDEX', 'FILE'), default=[], action='append',
                       help='全局尝试序号和已完成侧文件，按采集顺序重复指定')
    audit.add_argument('--attempts', type=Path, help='包含所有采集尝试的末次快照')
    audit.add_argument('--checkpoint', help='独立保留的末次快照摘要')
    plan = commands.add_parser('plan', help='复核已冻结的结果，生成 RSI 建议或回退演练')
    plan.add_argument('file', type=Path)
    plan.add_argument('--review', type=Path, required=True)
    plan.add_argument('--policy', type=Path, default=summary.POLICY)
    plan.add_argument('--holdout', type=Path)
    suite = commands.add_parser('suite', help='跨场景复核，输出或重算判定记录')
    suite.add_argument('file', type=Path)
    suite.add_argument('--policy', type=Path, default=summary.POLICY)
    suite.add_argument('--verify', type=Path, help='核对已保存的复核结果')
    replay = commands.add_parser('replay', help='从本地宿主档案复算服务指标')
    mode = replay.add_mutually_exclusive_group()
    mode.add_argument('--primary', action='store_true', help='只读复算同一仓库主工作区的本机档案')
    mode.add_argument('--follow', action='store_true', help='随现有 RSI 状态页刷新，无额外定时任务')
    commands.add_parser('unfollow', help='停止随 RSI 刷新，保留快照')
    args = parser.parse_args()
    if args.action == 'register':
        result = schedule.register(pipeline.read(args.policy), (pipeline.read(p) for p in args.window),
                                   track_attempts=args.track_attempts)
    elif args.action == 'attempt':
        previous = pipeline.read(args.previous) if args.previous else None
        if args.previous and not isinstance(previous, dict):
            parser.error('前一份采集快照无效。')
        completed = None
        if args.completed:
            side, path = args.completed
            if not args.failed or side not in ('left', 'right'):
                parser.error('--completed 需配合 --failed，标明已完成侧 left 或 right。')
            completed = (side, pipeline.read(Path(path)))
        result = attempts.record(pipeline.read(args.parity), pipeline.read(args.policy),
                                 previous, begin=args.begin, failed=args.failed, completed=completed,
                                 pair=[pipeline.read(p) for p in args.record] if args.record else None)
    elif args.action == 'demo' and args.requests:
        if not args.holdout or args.fixture or args.engine or args.short_gap_ns is not None:
            parser.error('请求清单只与 --holdout 和可选的 --window 配合使用。')
        result = scenarios.requests(args.window)
    elif args.action == 'demo':
        if args.holdout and args.fixture:
            parser.error('请一次只生成一个窗口。')
        if (args.engine or args.short_gap_ns is not None) and not (args.fixture or args.holdout):
            parser.error('选择引擎或文本间隔时请指定 --fixture 或 --holdout。')
        if args.window is not None and not args.holdout:
            parser.error('窗口编号仅适用于 --holdout。')
        result = (scenarios.fixture(args.engine or 'vllm', holdout=args.holdout,
                                    window=args.window, short_gap_ns=args.short_gap_ns)
                  if args.fixture or args.holdout else scenarios.smoke())
    elif args.action == 'parity':
        inputs = [pipeline.read(p) for p in (args.left, args.left_review, args.right,
                                             args.right_review, args.policy)]
        result = (parity.verify(*inputs, pipeline.read(args.verify)) if args.verify
                  else parity.compare(*inputs))
    elif args.action == 'series':
        initial = [pipeline.read(p) for p in args.initial]
        pairs = ([pipeline.read(p) for p in pair] for pair in args.holdout)
        inputs = [initial, pairs, pipeline.read(args.parity), pipeline.read(args.policy)]
        if not args.holdout and not args.attempts:
            parser.error('请提供留出窗口或采集尝试记录。')
        if args.attempts and not args.checkpoint:
            parser.error('请提供独立保留的采集快照摘要。')
        if any(not index.isdecimal() or int(index) < 1 for index, _ in args.partial):
            parser.error('--partial 使用从 1 开始的全局尝试序号。')
        partials = ((int(index), pipeline.read(Path(path))) for index, path in args.partial)
        options = dict(journal=pipeline.read(args.attempts) if args.attempts else None,
                       checkpoint=args.checkpoint, partials=partials if args.partial else None)
        result = (series.verify(*inputs, pipeline.read(args.verify), **options) if args.verify
                  else series.assess(*inputs, **options))
    elif args.action == 'rehearse':
        windows = [[pipeline.read(p) for p in pair] for pair in (args.initial, args.holdout)]
        inputs = [*windows, pipeline.read(args.parity), pipeline.read(args.policy)]
        result = (rehearsal.verify(*inputs, pipeline.read(args.verify)) if args.verify
                  else rehearsal.rehearse(*inputs))
    elif args.action == 'plan':
        result = rollout.plan(pipeline.read(args.file), pipeline.read(args.review),
                              pipeline.read(args.policy),
                              pipeline.read(args.holdout) if args.holdout else None)
    elif args.action == 'suite':
        bundle, policy = (pipeline.read(p) for p in (args.file, args.policy))
        result = (pipeline.verify(bundle, policy, pipeline.read(args.verify))
                  if args.verify else pipeline.run(bundle, policy))
    elif args.action == 'evaluate':
        doc = pipeline.normalize(pipeline.read(args.file))
        result = contract.evaluate(doc, pipeline.read(args.policy))
        if 'nodes' in doc:
            result['placement'] = placement.inventory(result['service'], doc['nodes'], result['policy']).plans
            capacity = placement.replica_capacity(result['placement'], result['policy'])
            if capacity:
                result['replica_capacity'] = capacity
    if args.action in ('evaluate', 'demo', 'suite', 'plan', 'parity', 'rehearse', 'series', 'register', 'attempt'):
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return
    with cycle.locked() as acquired:
        loop.check(acquired, 'RSI 正在运行，本次未写入')
        follow = cycle.RUN/'ops/follow'
        if args.action == 'unfollow':
            follow.unlink(missing_ok=True)
            report.refresh()
            print('已停止联动，保留原始证据和快照。')
            return
        loop.check(not (loop.ROOT/'PAUSE').exists(), 'RSI 已暂停')
        if args.primary:
            from .source import primary_archive
            with primary_archive() as primary:
                output = summary.refresh(source_root=primary)
        else:
            output = summary.refresh()
        if args.follow:
            summary.atomic(follow, 'ops-replay-v1\n')
        report.refresh(update_ops=False)
        print(cycle.RUN/'OPS.md')
        print(output)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, UnicodeError, RecursionError):
        sys.exit('输入格式或字段无效。')
    except (OSError, ValueError, ArithmeticError, IndexError, AttributeError) as exc:
        sys.exit(f'评估未完成，检查数据和配置。{type(exc).__name__} {exc}')
