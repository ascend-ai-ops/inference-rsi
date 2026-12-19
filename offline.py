"""Read-only Omni triage. Fetch only fixed public GitHub resources, never execute them."""
import argparse
import ast
import csv
import hashlib
import io
import http.client
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent
REPO = 'sgl-project/sglang-omni'
MODEL = 'sglang_omni/models/minicpm_o'
OMNI = 'tests/omni_gil'
REVIEW = ('image_processing.py', 'preprocessor.py')
QUERY = f'repo:{REPO} is:pr minicpm image preprocess'
SEARCH = 'https://api.github.com/search/issues?' + urllib.parse.urlencode({'q': QUERY, 'per_page': 50})
URLS = {k: f'https://raw.githubusercontent.com/{REPO}/main/{MODEL}/components/{k}' for k in REVIEW}
URLS['pulls'] = SEARCH
FEATURES = {
    'merge': r'\b(?:np\.concatenate|torch\.cat|torch\.stack)\(',
    'pixel_upload': r'from_numpy\((?:a|flat|host|np\.array\(image\.convert).*?\)\.to\(',
    'lookup': r'torch\.index_select\(',
    'cpu_return': r'\.cpu\(\)\.numpy\(\)',
    'cuda_table': r'\bself\.normalized_pixels\[',
    'cuda_gate': r'\bdevice.type\s*==\s*[\x22\x27]cuda',
    'pack': r'pack_tensor\(y,',
    'tile': r'for tile in .*get_sliced_images',
    'thread_limit': r'FactoryArgs\(max_concurrency=\d+\)',
    'threaded': r'return ThreadedSimpleScheduler\(',
    'worker_limit': r'max_workers=self\.max_concurrency',
    'batch_send': r"layout==['\x22]batch.*send\(",
    'cpu_table': r'\b(?:table|lut)\[(?:in|x)\[i\]\]',
    'cpu_adapter': r'lib\.normalize\(arr',
}
BAD = (OSError, ValueError, KeyError, IndexError, TypeError, SyntaxError)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def dumps(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n'

def inspect_source(data, python=True):
    source = data.decode('utf-8')
    if python:
        ast.parse(source)
    markers = {}
    for name, regex in FEATURES.items():
        hits = [source.count('\n', 0, m.start()) + 1 for m in re.finditer(regex, source)]
        if hits:
            markers[name] = hits[:6]
    return dict(sha256=sha(data), lines=markers)

def local(root):
    parent = root.parent
    location = parent / 'repos/sglang-omni'
    targets = [root/'omni/candidate.py', root/'omni/local_search.py', location/'sglang_omni/scheduling/threaded_simple_scheduler.py']
    targets += [location/MODEL/x for x in ('config.py', 'stages.py', *(f'components/{x}' for x in REVIEW))]
    targets += [parent/OMNI/x for x in ('size16/E/affinity14.py', 'size16/A/adapter.py',
                                        'size16/prototype/norm.c', 'cpu15/bridge74.py')]
    # Search experimental Python sources for other merged-upload implementations.
    for path in sorted((parent/OMNI).rglob('*.py')):
        if 'results' in path.parts or path.is_symlink():
            continue
        try:
            if path.stat().st_size < 1024**2:
                b = path.read_bytes()
                if b'index_select(' in b and (b'concatenate(' in b or b'torch.cat(' in b):
                    targets.append(path)
        except OSError:
            continue
    found, missing = {}, []
    for path in sorted(set(targets)):
        key = path.relative_to(parent).as_posix()
        try:
            found[key] = inspect_source(path.read_bytes(), path.suffix == '.py')
        except BAD as exc:
            missing.append([key, type(exc).__name__])
    return dict(files=found, unavailable=missing)

def fetch(key, timeout):
    url = URLS[key]
    log = dict(url=url)
    try:
        req = urllib.request.Request(url, headers={'User-Agent':'Omni-RSI-readonly'})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(2_000_001)
        if len(body)>2_000_000:
            raise ValueError('oversize')
        if key != 'pulls':
            return dict(log, state='ok', **inspect_source(body))
        data = json.loads(body)
        items = data['items']
        ids = []
        for item in items:
            if not item['html_url'].startswith('https://github.com/'+REPO+'/pull/'):
                continue
            if re.search(r'mini.?cpm|pre.?process|image',item['title'],re.I):
                ids.append(dict(number=int(item['number']), merged=bool(item['pull_request'].get('merged_at')),
                                state=item['state'], title=item['title'][:140]))
        partial = data['incomplete_results'] or len(items)<data['total_count']
        return dict(log, state='partial' if partial else 'ok', query=QUERY, total=data['total_count'],
                    scanned=len(items), matches=sorted(ids,key=lambda x:x['number']))
    except urllib.error.HTTPError as exc:
        return dict(log, state='unknown', reason=f'HTTP {exc.code}')
    except (OSError, ValueError, TypeError, KeyError, SyntaxError, AttributeError, http.client.HTTPException) as exc:
        return dict(log, state='unknown', reason=type(exc).__name__)

def upstream(network, timeout):
    if not network:
        return 'disabled', {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(URLS, pool.map(lambda k:fetch(k,timeout), URLS)))
    states = {r['state'] for r in results.values()}
    return ('ok' if states=={'ok'} else 'unavailable' if states=={'unknown'} else 'partial'), results

def check(flag):
    if not flag:
        raise ValueError('invalid trial data')

def thread_evidence(raw, stages):
    """Link the short text to the image requests by (pid,tid) and monotonic time."""
    events = defaultdict(dict)
    for line in stages.splitlines():
        p = line.split()
        if len(p)!=7 or p[5]!='preprocessing' or p[6] not in ('stage_dispatch','preprocess_start','preprocess_end'):
            continue
        t,_,pid,tid,r,_,event = p
        check(event not in events[r])
        events[r][event] = int(t), (int(pid),int(tid))
    groups = defaultdict(dict)
    for line in raw.splitlines():
        w=json.loads(line)
        mode=w.get('mode',w.get('tag'))
        if mode == 'T' or w['n']<0:
            continue
        rows=w['rows']
        check(mode in ('N','A','E','device_lut','batch_lut') and len(rows)==6 and w['n'] not in groups[mode])
        short=events[rows[1]['rid']]
        dispatch=short['stage_dispatch'][0]
        start,worker=short['preprocess_start']
        check(rows[1]['start']<=dispatch<=start<=rows[1]['end'])
        images=[events[r['rid']] for r in rows[2:]]
        for row,v in zip(rows[2:],images):
            check(row['start']<=v['preprocess_start'][0]<=v['preprocess_end'][0]<=row['end'])
        ends = [v['preprocess_end'] for v in images]
        first=min(ends)
        busy = {v['preprocess_start'][1] for v in images
                if v['preprocess_start'][0] <= dispatch < v['preprocess_end'][0]}
        groups[mode][w['n']] = dict(all_busy=len(busy)==4, reused=worker in busy,
            reused_first=worker==first[1] and start>=first[0], wait_ms=(start-dispatch)/1e6,
            first_end_ms=(first[0]-dispatch)/1e6, gap_ms=(start-first[0])/1e6)
    check(set(groups) in ({'N','A','E'},{'N','A','device_lut','batch_lut'}))
    expected=set(range(len(groups['N'])))
    check(expected and all(set(v)==expected for v in groups.values()))
    result={}
    for mode,by_round in groups.items():
        stats={k:(sum if k in ('all_busy','reused','reused_first') else mean)(r[k] for r in by_round.values())
               for k in by_round[0]}
        result[mode]=dict(stats, n=len(by_round), rounds=by_round)
    return result

def trials(path, expected=None):
    try:
        log=path/'mixed.raw'
        traces=path/('mixed.stages' if (path/'mixed.stages').is_file() else 'stages.raw')
        raw, stages = log.read_bytes(), traces.read_bytes()
        digests = {log.name:sha(raw),traces.name:sha(stages)}
        if expected and any(expected.get('E/'+k)!=v for k,v in digests.items()):
            return dict(state='invalid',reason='archive digest mismatch')
        result=thread_evidence(raw.decode(),stages.decode())
        if (path/'bench.json').is_file():
            check(json.loads((path/'bench.json').read_text())['rounds']==result['N']['n'])
        return dict(state='ok',files=digests,groups=result)
    except BAD as exc:
        return dict(state='unknown',reason=type(exc).__name__)

def precedent(base):
    try:
        content=(base/'cpu15/delta74.csv').read_bytes()
        reader=csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
        matches=[r for r in reader if (r['h'],r['c'],r['a'],r['b'])==('kp','4','byte_each','byte_batch')]
        check(len(matches)==1)
        m=matches[0]
        return dict(state='ok',sha256=sha(content),wins=int(m['wins']),median=float(m['median']),rate=float(m['rate']))
    except BAD as exc:
        return dict(state='unknown',reason=type(exc).__name__)

def history(root):
    """Deduplicate substantive observations across retries. Ignore timestamps and report ids."""
    observations=set()
    for p in (root/'archive').glob('*/record.json'):
        try:
            r=json.loads(p.read_text())
            if not isinstance(r,dict) or r.get('kind')=='offline':
                continue
            fields={k:r[k] for k in ('decision','hypothesis','change','next','limits') if isinstance(r.get(k),str)}
            if fields:
                observations.add(sha(dumps(fields).encode()))
        except BAD:
            continue
    return sorted(observations)

def plan(d):
    sample=d.get('trial') or d['historical']
    if sample['state']!='ok':
        return '补采四图混跑的同一时钟、请求 ID 和线程事件。当前无法复核阻塞位置。'
    g=sample['groups']
    if 'batch_lut' in g:
        a,b=g['device_lut'],g['batch_lut']
        if b['wait_ms']>=a['wait_ms']:
            return '合并上传组的短文本平均等待未下降。优先核对主机拼接、同步及预处理线程占用，再看设备排队。'
        return '短文本平均等待已缩短，复核请求哈希、输出、零缓存、图片 TTFT、TPOT 和尾部。独立重启后反向交错复测。'
    if all(v['all_busy']==v['n']==v['reused'] for v in g.values()):
        return '先隔离上传粒度，核对四图首个返回时间与短文本等待是否一起缩短。若无效，再单独试验图文任务隔离。'
    return '先核对图文并发与线程复用条件，补采有代表性的到达时序，再判断是否继续上传方案。'

def analyze(root, evidence=None, network=True, timeout=7):
    parent=root.parent/OMNI
    state,remote=upstream(network,timeout)
    manifest=root/'archive/1216-omni/source.json'
    try:
        expected=json.loads(manifest.read_text()) if manifest.exists() else None
        check(expected is None or isinstance(expected,dict))
        hist=trials(parent/'size16/E',expected)
    except BAD:
        hist=dict(state='invalid',reason='manifest')
    d=dict(schema=1,network=state,upstream=remote,local=local(root),archive=history(root),
           historical=hist,batch_precedent=precedent(parent))
    if evidence:
        d['trial']=trials(evidence)
    d['next']=plan(d)
    d['id']=sha(dumps(d).encode())
    return d

def render(d):
    lines=['# Omni 无卡复核', '', '**下一步**  '+d['next'], '',
           '## 源码与查重', '',
           '只读比对 MiniCPM-o 图像处理与接入文件、上游相关 PR 的标题及编号、本地实验源码。代码标记只能定位候选行。缺失、鉴权失败或检索范围有限时，重复性仍待确认。']
    def feature(name):
        return [k for k,v in d['local']['files'].items() if name in v['lines']]
    if feature('cpu_adapter') and feature('cpu_table'):
        lines.append('- CPU 查表已有 Python 接入和 C 查表原型。保持模型原有布局，跨平台收益需另测。')
    elif feature('cpu_table'):
        lines.append('- 本地 CPU 微测含逐元素查表。该微测不能证明服务端或双机收益。')
    if any(k in feature('merge') and k in feature('lookup') for k in feature('cpu_return')):
        lines.append('- 本地已有合并后查表再回传 CPU 的代码，不能以合并上传本身主张原创。')
    if any(k in feature('pack') and k in feature('lookup') for k in feature('merge')):
        lines.append('- 候选代码同时含合并、查表和设备重排。检查其是否保留逐块索引类型与布局。')
    if feature('threaded') and feature('thread_limit') and feature('worker_limit'):
        lines.append('- 本地配置、阶段工厂和调度器均命中线程池相关代码。需对齐实机版本和启动参数。')
    for path,entry in d['local']['files'].items():
        refs='，'.join(f'{k} L{"/".join(map(str,v))}' for k,v in entry['lines'].items())
        lines.append(f'- `{path}`  {refs or "无对应标记"}')
    if d['local']['unavailable']:
        lines.append(f'- {len(d["local"]["unavailable"])} 个本地文件缺失或无法解析，清单见 offline.json。')
    old=d['batch_precedent']
    if old['state']=='ok':
        lines.append(f"- 旧 cpu15/delta74.csv 中鲲鹏四并发 byte_each 改为 byte_batch，接收完成中位时延变化 {old['median']:+.2f}%，吞吐变化 {old['rate']:+.3f}%，获胜 {old['wins']} 轮。旧实验采用不同流和布局，仅作反例。")
    else:
        lines.append('- 缺少旧版接收完成时延对照，无法复核。')
    if d['network']=='disabled':
        lines.append('本轮跳过联网，最新公开实现仍待核对。')
    lines+=['',f"上游检查状态为 {d['network']}。查重范围限于公开 main 和一个关键词查询，未命中也不代表首创。"]
    for name,v in d['upstream'].items():
        if v['state']=='unknown':
            lines.append(f"- [{name}]({v['url']}) 获取失败，{v['reason']}，结论未知。")
        elif name=='pulls':
            ids='、'.join(f"[#{p['number']}](https://github.com/{REPO}/pull/{p['number']})" for p in v['matches'])
            lines.append(f"- [检索 PR]({v['url']}) 读入 {v['scanned']}/{v['total']} 项，按标题筛选 {ids or '未命中'}。")
        else:
            keys=v['lines']
            note='含设备归一化查表。' if 'cuda_table' in keys else ''
            lines.append(f"- [{name}]({v['url']})  {note}"+'，'.join(f'{k} L{vals[0]}' for k,vals in keys.items()))
    for key,title in [('historical','历史混跑'),('trial','指定轮次')]:
        if key not in d:
            continue
        x=d[key]
        lines+=['',f'## {title}','']
        if x['state']!='ok':
            lines.append(f"缺少完整可核对的混跑明细和线程事件，无法定位。状态 {x['state']}，原因 {x['reason']}。")
            continue
        lines+=['每轮由四张图片和长短两条文本构成。对齐请求 ID、进程与线程号，时间单位为 ms。N 为原版，A 为 CPU 查表，E 或 device_lut 为逐块上传后在设备执行查表和重排。batch_lut 为合并上传。','',
            '|路径|轮数|派发时四线程均在处理图片|短文本复用其一|复用最早返回者|派发至首图结束|首图结束至文本开始|派发至文本开始|',
            '|---|---:|---:|---:|---:|---:|---:|---:|']
        for m,v in x['groups'].items():
            lines.append(f"|{m}|{v['n']}|{v['all_busy']}|{v['reused']}|{v['reused_first']}|{v['first_end_ms']:.2f}|{v['gap_ms']:.2f}|{v['wait_ms']:.2f}|")
        lines+=['','首图指最早结束预处理的一张图。时间差可为负。线程处于预处理调用区间时也可能在等待设备。仅凭此表无法确定核、带宽或同步竞争，也不能代替同口径服务验证。']
    lines+=['','## 方案与排除条件','',
        '1. 固定 1152×768、7 图块、4 并发。长文本开始解码后发图，90 ms 后发短文本。轮换顺序，同一轮请求哈希一致，核对每轮前缀零命中。',
        '2. 只改变 uint8 上传粒度。记录主机拼接成本、上传次数和等待、逐块查表及重排、首图返回与短文本等待。按输出、TPOT、TTFT、E2E 和吞吐复核，诊断轮和无采集性能轮分开。',
        '3. 若等待未改善，另测文本任务隔离。加入 224 和 448 单图块回归组。场景、芯片和输出不可比时不下结论。']
    return '\n'.join(lines)+'\n'

def write_report(out,report):
    out.mkdir(parents=True,exist_ok=True)
    changed=False
    for name,text in [('offline.md',render(report)),('offline.json',dumps(report))]:
        file=out/name
        if not file.is_file() or file.read_bytes()!=text.encode():
            with tempfile.NamedTemporaryFile(dir=out,delete=False) as tmp:
                tmp.write(text.encode())
            os.replace(tmp.name,file)
            changed=True
    return {**{k:report[k] for k in ('id','network','next')},'changed':changed}

def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    cli.add_argument('--no-network',action='store_true')
    cli.add_argument('--timeout',type=float,default=7)
    cli.add_argument('--evidence',type=Path)
    args=cli.parse_args()
    if not 0<args.timeout<=60:
        cli.error('timeout must be in (0,60]')
    d=analyze(ROOT,args.evidence,not args.no_network,args.timeout)
    print(json.dumps(write_report(args.out,d),ensure_ascii=False))

if __name__=='__main__':
    main()
