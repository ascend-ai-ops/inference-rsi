"""Three fresh blocks of ten AB/BA pairs. Reference here is explicitly unroll2."""
import argparse
from pathlib import Path
import platform
from unittest.mock import patch
if __package__:
    from . import local_search as base
else:
    import local_search as base

def run(out):
    out.mkdir(parents=True,exist_ok=True)
    (out/'lookup.c').write_text(base.source())
    ops,compiler=base.compile_ops(out)
    lut=base.lookup_table()
    paired={'baseline':ops['unroll2'],'unroll4':ops['unroll4']}
    dims={**base.LOADS,'672':[(672,672)],'wide':[(1600,400)]}
    blocks=[]
    with patch.object(base,'LOADS',dims):
        for seed in (42021,42022,42023):
            stats,raw=base.measure(paired,['unroll4'],lut,seed)
            blocks.append(dict(seed=seed,raw=raw))
    base.write_json(out/'pairs.json',dict(arch=platform.machine(),compiler=compiler,blocks=blocks))
    base.write_json(out/'result.json',dict(decision='已测量四路相对两路展开，每负载 30 对。结论以独立复算为准。',
        limits='本机单线程合成输入，预热后计时，包含函数调用。未绑定核心，非服务端实测。',
        next='检查不同展开因子对应的编译器汇编，再确定是否值得在目标机复测。'))

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
