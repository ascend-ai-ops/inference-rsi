"""Paired single-thread LUT microbenchmark. A is unroll4, B is unroll8."""
import argparse
import platform
import subprocess
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import local_search as base
else:
    import local_search as base


def run(out):
    arch = platform.machine().lower()
    if arch not in ('arm64', 'aarch64'):
        raise RuntimeError('This comparison was reviewed only for AArch64')
    out.mkdir(parents=True, exist_ok=True)
    (out / 'lookup.c').write_text(base.source())
    ops, compiler = base.compile_ops(out)
    subprocess.run([compiler['command'][0], *base.FLAGS[:-1], '-S', 'lookup.c',
                    '-o', 'lookup.s'], cwd=out, check=True, timeout=45)
    # measure() prechecks the FP32 output and guards against an independent
    # reference, then warms both paths and alternates AB/BA on shared buffers.
    paired = {'baseline': ops['unroll4'], 'unroll8': ops['unroll8']}
    dims = {**base.LOADS, '672': [(672, 672)], 'wide': [(1600, 400)]}
    lut = base.lookup_table()
    blocks = []
    with patch.object(base, 'LOADS', dims):
        for seed in range(84021, 84026):
            _, raw = base.measure(paired, ['unroll8'], lut, seed)
            blocks.append(dict(seed=seed, raw=raw))
    base.write_json(out / 'pairs.json', dict(
        arch=arch, os=platform.system(), compiler=compiler, threads=1,
        affinity='default', baseline='unroll4', candidate='unroll8', blocks=blocks))
    base.write_json(out / 'result.json', dict(
        decision='已完成八路相对四路展开的测量，每负载 50 对。结论以独立复算为准。',
        limits='本机 ARM64 单线程合成 RGB，双方均按系统默认调度，未绑核。预热后计入调用开销，七图块按整组计时。未测鲲鹏、昇腾或服务时延。',
        next='对照同参数汇编与逐负载回退，核实编译器是否生成了不同的循环。'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out)
