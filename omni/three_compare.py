"""Compare three and four LUT lookups per loop iteration on the same RGB buffers."""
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
    if arch not in ('aarch64', 'arm64'):
        raise RuntimeError('AArch64 measurement required')
    out.mkdir(parents=True, exist_ok=True)
    original = base.source()
    # Append one function to the same compilation unit without changing A.
    with patch.object(base, 'FACTORS', (*base.FACTORS, 3)):
        source = base.source()
        if not source.startswith(original):
            raise ValueError('reference source changed')
        (out / 'lookup.c').write_text(source)
        ops, compiler = base.compile_ops(out)
    subprocess.run([compiler['command'][0], *base.FLAGS[:-1], '-S', 'lookup.c',
                    '-o', 'lookup.s'], cwd=out, check=True, timeout=45)
    paired = {'baseline': ops['unroll4'], 'unroll3': ops['unroll3']}
    lut = base.lookup_table()
    # All timed RGB lengths are multiples of three. Exercise tails outside timing.
    tails = [base.buffers(bytes(i % 256 for i in range(n)), lut, paired)[2]
             for n in [*range(13), 255, 256, 257, 258]]
    dims = {**base.LOADS, '672': [(672, 672)], 'wide': [(1600, 400)]}
    blocks = []
    with patch.object(base, 'LOADS', dims):
        for seed in range(34021, 34026):
            _, raw = base.measure(paired, ['unroll3'], lut, seed)
            blocks.append(dict(seed=seed, raw=raw))
    base.write_json(out / 'pairs.json', dict(arch=arch, os=platform.system(),
        baseline='unroll4', candidate='unroll3', threads=1, affinity='default',
        compiler=compiler, tails=tails, blocks=blocks))
    base.write_json(out / 'result.json', dict(
        decision='三路相对四路展开，每个负载 5 组共 50 对，按原始计时复算。',
        limits='本机普通 ARM64，单线程，系统默认调度，未绑核。同一编译单元仅改变循环展开因子。合成 RGB 数据预热后计时，含调用开销，七图块按整组计时。未测鲲鹏、昇腾或实际请求。',
        next='核对两种主循环的汇编。暂停展开因子枚举，优先核实混跑短文本等待中的线程交接开销。'))


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--out', type=Path, required=True)
    run(cli.parse_args().out)
