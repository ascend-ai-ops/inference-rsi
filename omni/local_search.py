"""Bounded CPU-only search. No model requests, model rankings or device inference."""
import argparse
import ctypes as C
import hashlib
import json
import math
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Synthetic RGB blobs. These are kernel inputs, not a reconstruction of a request.
LOADS = {'224': [(224,224)], '448': [(448,448)],
         '7tiles': [(546,364)] + [(448,448)] * 6}
ROUNDS = 10
MAX_RMAD = .08
FACTORS = (2,4,8)
SEEDS = {'search': 36673, 'holdout': 91591}
FLAGS = ['-O3','-std=c11','-fPIC','-ffp-contract=off',
         '-dynamiclib' if sys.platform=='darwin' else '-shared']
BASE = """#include <stdint.h>
#include <stddef.h>
void baseline(const uint8_t *restrict x, float *restrict y, size_t n, const float *restrict table) {
    for (size_t i=0; i<n; ++i) y[i] = table[x[i]];
}
"""


def source():
    code = BASE
    for width in FACTORS:
        code += f"""
void unroll{width}(const uint8_t *restrict x, float *restrict y, size_t n, const float *restrict table) {{
    size_t i=0;
    for (; i+{width}<=n; i+={width}) {{
"""
        for j in range(width):
            code += f'        y[i+{j}] = table[x[i+{j}]];\n'
        code += """    }
    for (; i<n; ++i) y[i] = table[x[i]];
}
"""
    return code


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False)


def lookup_table():
    def f32(n):
        return C.c_float(n).value
    return (C.c_float*256)(*(f32(f32(f32(i/255.)-.5)/.5) for i in range(256)))


def reference(data, lut):
    # Byte lanes provide an independent little- or big-endian reference.
    raw = bytes(lut)
    dst = bytearray(4*len(data))
    for lane in range(4):
        dst[lane::4] = data.translate(raw[lane::4])
    return bytes(dst)


def compile_ops(out):
    cc = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    if not cc:
        raise RuntimeError('缺少 C11 编译器')
    version = subprocess.check_output([cc,'--version'],timeout=10,text=True)
    args = [cc,*FLAGS,'lookup.c','-o','lookup.so']
    with tempfile.TemporaryDirectory() as d:
        shutil.copyfile(out/'lookup.c',Path(d)/'lookup.c')
        subprocess.run(args,cwd=d,check=True,timeout=45,capture_output=True,text=True)
        lib = C.CDLL(str(Path(d)/'lookup.so'))
        binary = sha((Path(d)/'lookup.so').read_bytes())
    ops = {}
    for name in ['baseline'] + [f'unroll{i}' for i in FACTORS]:
        fn = getattr(lib,name)
        fn.restype = None
        fn.argtypes = [C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
        ops[name] = fn
    return ops, dict(command=args, version=version, binary_sha256=binary)


def buffers(data,lut,ops):
    n = len(data)
    x = (C.c_uint8*n).from_buffer_copy(data)
    y = (C.c_float*(n+2))()
    ptr = C.cast(C.byref(y,4),C.c_void_p)
    expected = reference(data,lut)
    guard = b'\xa5'*4
    for name,fn in ops.items():
        C.memset(y,0xa5,C.sizeof(y))
        fn(x,ptr,n,lut)
        if bytes(y) != guard + expected + guard:
            raise ValueError(f'{name} FP32 or guard mismatch at length {n}')
    return (x,ptr,n,lut), y, dict(n=n,input_sha256=sha(data),expected_sha256=sha(expected),
                                   verified=list(ops))


def assess(pairs):
    if len(pairs)!=ROUNDS or any(not (math.isfinite(t) and t>0)
                                for p in pairs for t in (p['a'],p['b'])):
        raise ValueError('invalid or insufficient measurements')
    if [p['order'] for p in pairs] != ['AB','BA']*(ROUNDS//2):
        raise ValueError('unpaired order')
    median = statistics.median
    def mad(a):
        center = median(a)
        return median(abs(x-center) for x in a)
    gains = [1-p['b']/p['a'] for p in pairs]
    a,b = ([p[k] for p in pairs] for k in ('a','b'))
    noise = max(mad(a)/median(a),mad(b)/median(b),mad(gains))
    wins = sum(v>0 for v in gains)
    reject = []
    if median(gains)<=0 or sum(b)>=sum(a):
        reject.append('未缩短或回退')
    if noise>MAX_RMAD or median(gains)<=3*mad(gains):
        reject.append('离散过大或收益未超出波动')
    if wins<8:
        reject.append('方向不稳')
    return dict(a_ns_median=median(a), b_ns_median=median(b),
                median_gain_pct=100*median(gains), wins=wins, noise=noise,
                rejection=reject)


def measure(ops,names,lut,seed):
    rng = random.Random(seed)
    results = {name:{} for name in names}
    raw = {}
    for load, dims in LOADS.items():
        chosen = {'baseline':ops['baseline'], **{m:ops[m] for m in names}}
        data = [buffers(rng.randbytes(3*h*w),lut,chosen) for w,h in dims]
        args = [b[0] for b in data]
        repeats = max(1, math.ceil(2_000_000/sum(a[2] for a in args)))
        pairs = {name:[] for name in names}
        def timed(fn):
            start = time.perf_counter_ns()
            for _ in range(repeats):
                for a in args:
                    fn(*a)
            return (time.perf_counter_ns()-start)/repeats
        for fn in chosen.values():
            timed(fn)
        for r in range(ROUNDS):
            order = list(names)
            rng.shuffle(order)
            for name in order:
                seq = 'AB' if r%2==0 else 'BA'
                times = {tag.lower():timed(chosen['baseline' if tag=='A' else name]) for tag in seq}
                pairs[name].append(dict(order=seq,position=order.index(name),**times))
        for name in names:
            results[name][load] = assess(pairs[name])
        raw[load] = dict(repeats=repeats,tiles=[b[2] for b in data],pairs=pairs)
    return results, raw


def passes(loads):
    return set(loads)==set(LOADS) and all(not m['rejection'] for m in loads.values())


def nominate(search):
    # Lock exactly one before generating holdout inputs. No reselection on holdout.
    return max(search,key=lambda n: (passes(search[n]),
                                      min(x['median_gain_pct'] for x in search[n].values())))


def run(out):
    out = Path(out).resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/'lookup.c').open('x') as f:
        f.write(source())
    with (out/'runner.py').open('xb') as f:
        f.write(Path(__file__).read_bytes())
    ops, compiler = compile_ops(out)
    lut = lookup_table()
    tests = [buffers(bytes(range(256)),lut,ops)[2]]
    for n in [0,1,2,3,4,7,8,9,15,16,17,31,32,33,30003]:
        tests.append(buffers(random.Random(n).randbytes(n),lut,ops)[2])
    search,raw = measure(ops,list(ops)[1:],lut,SEEDS['search'])
    name = nominate(search)
    write_json(out/'search.json',dict(nominee=name,raw=raw,summary=search))
    holdout,holdraw = measure(ops,[name],lut,SEEDS['holdout'])
    write_json(out/'holdout.json',dict(nominee=name,raw=holdraw,summary=holdout))
    passed = passes(search[name]) and passes(holdout[name])
    result = dict(scope='本机单线程 CPU 查表微测，合成 RGB 输入，单位为 ns/次负载',
                  platform=platform.platform(), machine=platform.machine(), python=sys.version,
                  compiler=compiler, shapes=LOADS, seeds=SEEDS, rounds=ROUNDS, table_sha256=sha(bytes(lut)),
                  tests=tests, reference='baseline', baseline_sha256=sha(BASE.encode()),
                  search=search, holdout=holdout, nominee=name, accepted=passed,
                  decision=(f'{name} 通过本地搜索与留出，保留候选。' if passed else
                            '候选在搜索或留出中出现回退、方向不稳或波动较大，保留固定基线。'),
                  next=('在目标双机复测同一份代码与负载，独立验证服务收益。' if passed else
                        '检查循环展开后的指令与访存行为，保留反例，避免重复调参。'))
    result['files'] = {p:sha((out/p).read_bytes()) for p in
                       ['lookup.c','runner.py','search.json','holdout.json']}
    write_json(out/'result.json',result)
    with (out/'result.sha256').open('x') as f:
        f.write(sha((out/'result.json').read_bytes())+'  result.json\n')
    return result


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--out',required=True,type=Path)
    result = run(args.parse_args().out)
    print(json.dumps({k:result[k] for k in ('decision','next','nominee','accepted')},ensure_ascii=False))
