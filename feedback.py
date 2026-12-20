"""Evidence-level credits and penalties. No candidate-supplied decisions are scored."""
from collections import defaultdict
from pathlib import Path
import json
from statistics import median
import zipfile

import loop
from omni.local_search import assess
from omni.score import evaluate

VERSION='omni-reward-v1'

def load(p):
    return json.loads(p.read_text())

def verify(folder):
    manifest=load(folder/'manifest.json')
    for k,h in manifest.items():
        loop.check(Path(k).name==k and loop.digest(folder/k)==h,'archive drift')
    loop.check(set(manifest)=={p.name for p in folder.iterdir() if p.is_file()}-{'manifest.json'},'manifest incomplete')

def event(topic,utility,knowledge,reason,**values):
    return dict(topic=topic,reward=max(0,utility),punish=max(0,-utility),
                evidence=knowledge,reason=reason,**values)

def micro(topic,raw,fn):
    loop.check({'7tiles','224','448'}<=set(raw),'missing shape')
    stats={k:assess(v['pairs'][fn]) for k,v in raw.items()}
    gains={k:round(v['median_gain_pct'],3) for k,v in stats.items()}
    if any(v['median_gain_pct']<0 and v['wins']<=2 for v in stats.values()):
        return event(topic,-3,1,'微测出现稳定回退，原方案降权',gain_pct=gains)
    if all(not v['rejection'] for v in stats.values()):
        return event(topic,2,1,'逐负载微测通过，仅作同类复测线索',gain_pct=gains)
    return event(topic,0,0,'波动或方向不一致，暂不计分',gain_pct=gains)

def github(folder,arch):
    with zipfile.ZipFile(folder/(arch+'.zip')) as z:
        def doc(suffix):
            names=[k for k in z.namelist() if k.endswith('/search/'+suffix)]
            loop.check(len(names)==1,'expected one report')
            return json.loads(z.read(names[0]))
        confirm=any(n.endswith('/search/confirm.json') for n in z.namelist())
        data=doc('confirm.json' if confirm else 'holdout.json')
        cloud=json.loads(z.read('cloud.json'))
        loop.check(cloud['arch']==arch and cloud['commit']==load(folder/'record.json')['commit'],'host mismatch')
        name='unroll4' if confirm else data['nominee']
        events=[micro(arch+'/'+name,data['raw'],name)]
        if confirm and data['exact_baseline']:
            events.append(event(arch+'/unchanged',0,0,'复用原函数，测量波动不计收益'))
        return events

def service(score):
    if not score['valid_output']:
        return event('npu/batch',-6,0,'输出不一致，阻断采纳')
    status=score['status']
    if status=='regression':
        return event('npu/batch',-4,1,'混跑指标出现回退，保留反例')
    if status=='review':
        return event('npu/batch',3,1,'同机混跑待复核，未判定鲲鹏亲和')
    return event('npu/batch',0,0,'不足以判定')

def compare_unroll(doc):
    blocks=doc['blocks']
    loop.check([b['seed'] for b in blocks]==[42021,42022,42023],'unpaired seeds')
    medians={}
    wins={}
    spread={}
    for shape in ('224','448','7tiles','672','wide'):
        groups=[b['raw'][shape] for b in blocks]
        for g in groups:
            loop.check(g['tiles'] and all(set(t['verified'])=={'baseline','unroll4'} for t in g['tiles']),'unverified output')
            assess(g['pairs']['unroll4'])
        values=[100*(1-p['b']/p['a']) for g in groups for p in g['pairs']['unroll4']]
        m=median(values)
        medians[shape]=round(m,3)
        spread[shape]=round(median(abs(x-m) for x in values),3)
        wins[shape]=sum(x>0 for x in values)
    bad=any(wins[k]<=6 and medians[k]<-3*spread[k] for k in wins)
    good=all(wins[k]>=24 and medians[k]>3*spread[k] for k in wins)
    label='出现稳定回退' if bad else '全部负载通过' if good else '未确认全部负载的稳定优势'
    return event(doc['arch']+'/4-vs-2',-3 if bad else 2 if good else 0,1,label,
                 gain_pct=medians,mad_pct=spread,wins=wins)

def compare_eight(doc):
    return _against_four(doc,8,84021)

def compare_three(doc):
    tails=doc['tails']
    loop.check([x['n'] for x in tails]==[*range(13),255,256,257,258]
               and all(x['verified']==['baseline','unroll3'] for x in tails),'tail verification failed')
    result=_against_four(doc,3,34021)
    # The hypothesis and the existing stability/credit threshold are distinct.
    result['hypothesis_supported'] &= all(n>25 for n in result['wins'].values())
    result['tail_checks']=len(tails)
    return _block_stats(doc,result)

def _mixed_inputs():
    base=loop.ROOT.parent/'tests/omni_gil/size16'
    manifest=loop.DB/'1216-omni/source.json'
    try:
        refs=load(manifest)
        if any(loop.digest(base/'E'/k)!=refs['E/'+k] for k in ('mixed.raw','mixed.stages','mixed.py','live_switch.py')):
            return None
        if loop.digest(base/'omni_meter.py')!='eba92ec24a4e5174c1b112371a05cf25a4164b185e1cc9f1a54a982ce14983df':
            return None
        if loop.digest(base/'code.sha')!='5edc76232a2d04b6b1c71d0cd8a51de8220c9f65ba02c1c037da1adc694ec31e':
            return None
        raw,stages=((base/'E'/k).read_text() for k in ('mixed.raw','mixed.stages'))
    except (OSError,KeyError,ValueError):
        return None
    return raw,stages

def tilecall(folder):
    from omni import capacity, local_search as lut, natural, tilecall as trial
    from omni import queued_cancel, segmented_text, text_route
    from omni import defer as recorder
    from omni.tilecall_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('tilecall',0,0,'图块调用对照的配置、时序或独立性证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (loop.digest(Path(recorder.__file__))!=trial.fresh.DEFER_PIN or doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(natural.__file__))!=trial.HARNESS or doc['harness']!=trial.HARNESS
                or doc['history']!=trial.HISTORY or doc['compiler']['flags']!=[*lut.FLAGS[:-1],'-fno-lto']
                or doc['compiler']['link']!=['-fno-lto',lut.FLAGS[-1]]
                or doc['compiler']['same_kernel'] is not True
                or doc['compiler']['wrapper']!=lut.sha(trial.WRAPPER)
                or (folder/'tiles.c').read_bytes()!=trial.WRAPPER
                or doc['compiler']['objects']!={k:loop.digest(folder/k) for k in ('lookup.o','tiles.o')}
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=639724
                or doc['compiler']['machine'].lower() not in ('aarch64','arm64')):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        previous=trial.old_inputs(loop.DB)
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown

        for rows in doc['loads'].values():
            for pair in rows:
                if not previous.isdisjoint(pair['inputs'].values()):
                    return unknown
        counts=trial.diagnostics(doc) if checked['loads'] else {}
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('tilecall',0,1,**checked,pins=pins,counts=counts,
                 basis='普通ARM64，五图紧接文本，图4文1独立准入同池。A逐块调用，B多块时计算区间内建描述符并经一次C入口逐块调用。'
                       '独立编译禁LTO，核对原C指纹、包装源码、两个目标文件、同库函数指针检查记录、计时、实际图块数、跨语言调用、双缓冲、重置、校验和输出。'
                       '每类50对奇数AB偶数BA，保留首对。本轮500张输入与历史3000张无重合。'
                       'rows依次为A/B五图整批、A/B文本等待、A/B首图入队到最早开始，单位纳秒。'
                       '七图块A减B整体至少40胜，两顺序各至少20胜，整批配对差中位数严格大于3倍MAD，文本等待中位数不得增加。224只参照。')

def fresh(folder):
    from omni import capacity, local_search as lut, natural, fresh as trial
    from omni import queued_cancel, segmented_text, text_route
    from omni import defer as recorder
    from omni.fresh_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('fresh',0,0,'新图对照的配置、时序或独立性证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (loop.digest(Path(recorder.__file__))!=trial.DEFER_PIN or doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(natural.__file__))!=trial.HARNESS or doc['harness']!=trial.HARNESS
                or doc['history']!=trial.HISTORY or doc['compiler']['flags']!=lut.FLAGS
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=951783
                or doc['compiler']['machine'].lower() not in ('aarch64','arm64')):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        previous=trial.old_inputs(loop.DB)
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown

        for rows in doc['loads'].values():
            for block in rows:
                for key in 'XY':
                    if not previous.isdisjoint(block[key]['inputs'].values()):
                        return unknown
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('fresh',0,1,**checked,pins=pins,
                 basis='每区块先准备X和Y两批不同图片，交替平衡XY和YX，同一区块两对均按相同AB或BA顺序且均立即校验。'
                       '本地核对1000张合成新图输入指纹与历史2000张无重合，逐臂复查准备与就绪时点、重置、校验、事件、缓冲区间、输出、调用与配置。'
                       'first和second按执行先后给出各对首次派发至最早开始的后臂减先臂有符号差。gain=abs(first)-abs(second)，均为纳秒。'
                       '七图块AB和BA各须至少20/25严格缩小且区块差值中位数为正，224只参照。只判断新图下的测量先后现象，延后校验假设保持否证。')

def defer(folder):
    from omni import capacity, local_search as lut, natural, defer as trial
    from omni import queued_cancel, segmented_text, text_route
    from omni.defer_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('defer',0,0,'校验时机对照的配置、时序或独立性证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(natural.__file__))!=trial.HARNESS or doc['harness']!=trial.HARNESS
                or doc['history']!=trial.HISTORY or doc['compiler']['flags']!=lut.FLAGS
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=834021
                or doc['compiler']['machine'].lower() not in ('aarch64','arm64')):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        previous=trial.old_inputs(loop.DB)
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown

        for rows in doc['loads'].values():
            for block in rows:
                if not previous.isdisjoint(block['inputs'].values()):
                    return unknown
        overview=trial.context(doc) if checked['loads'] else {}
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('defer',0,1,**checked,pins=pins,overview=overview,
                 basis='同配置 A/A，每个区块内 C 每臂立即校验，D 第二臂校验后再校验第一臂。两方案使用相同两组互不重叠输出、相同输入和工作池。'
                       '本地复算逐臂核对重置、校验时间、原始事件、内存范围、摘要、调用与预算。500张与历史1500张输入不重复。'
                       'plan 表示方法顺序。c和d分别为两臂最早图片派发至最早开始的用时差，后执行减先执行，gain=abs(c)-abs(d)，单位纳秒。'
                       '七图块AB和BA各须至少20/25严格缩小且改善中位数为正，224仅参照。'
                       'overview 中 C1/C2/D1/D2 按方案和执行位置给出整批、文本等待、校验中位数，单位纳秒。extra_bytes为额外输出字节。')

def dispatch(folder):
    from omni import dispatch as trial
    from omni.dispatch_check import verify as check
    unknown=event('dispatch',0,0,'原始时序或启动前拆分证据不足',verdict='undetermined')
    try:
        doc=load(folder/'result.json')
        if 'blocker' in doc or doc['source']!=trial.SOURCE or doc['manifest']!=trial.MANIFEST:
            return unknown
        raw,prior=trial.archive(loop.DB)
        checked=check(raw,prior,doc['rows'])
        if checked['verdict']=='undetermined':
            return unknown
        review={k:[row['delta'] for row in rows] for k,rows in doc['rows'].items()}
        # An index marks a change of image between the dispatch and start markers.
        cross={k:[[i for i,row in enumerate(rows,1) if row['ids'][side][2]!=row['ids'][side][3]]
                  for side in (0,1)] for k,rows in doc['rows'].items()}
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('dispatch',0,1,**checked,source=trial.SOURCE,manifest=trial.MANIFEST,
                 original=trial.startup.SOURCE,review=review,cross=cross,
                 basis='对照原始 A/A 和上轮启动前拆分，核验两份清单、时钟、配置、调用与输出。原执行顺序检验仍未通过。'
                       '每负载5组各10对，奇数AB偶数BA。review每行依次为入队至出队、出队至派发、派发至开始和上轮启动前总差，均为后执行减先执行的纳秒数。'
                       '各取五图最早标记。cross分先后两侧列出首次派发与开始属于不同图片的序号，从1开始。派发标记在submit前。'
                       '七图块两种顺序均须启动前净差为正且末段净差严格过半。224仅参照。不推断具体线程等待或硬件原因。')

def startup(folder):
    from omni import startup as trial
    from omni.startup_check import verify as check
    unknown=event('startup',0,0,'原始事件或逐对拆分证据不足',verdict='undetermined')
    try:
        doc=load(folder/'result.json')
        if ('blocker' in doc or doc['source']!=trial.SOURCE or doc['manifest']!=trial.MANIFEST):
            return unknown
        raw=trial.archive(loop.DB)
        checked=check(raw,doc['rows'])
        if checked['verdict']=='undetermined':
            return unknown
        review={k:[row['delta'] for row in rows] for k,rows in doc['rows'].items()}
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('startup',0,1,**checked,source=trial.SOURCE,manifest=trial.MANIFEST,review=review,
                 basis='固定原先未通过顺序检验的 A/A 记录，核验完整清单、原始时序、调用与输出，不重跑。'
                       '每种尺寸5组各10对，奇数AB偶数BA。review的每行依次为启动前、启动后、整批的后执行减先执行有符号纳秒数。'
                       '首图入队到任一图片最早开始，再到五图全部发布。整批差逐对守恒，启动后包含排队与发布。'
                       '主检验七图块两种顺序均须整批净差为正且启动前净差严格过半，224仅参照。只判断固定档案的时间分布。')

def position(folder):
    from omni import capacity, local_search as lut, natural, position as trial
    from omni import queued_cancel, segmented_text, text_route
    from omni.position_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('position',0,0,'A/A 的固定指纹、时序或独立性证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(natural.__file__))!=trial.HARNESS or doc['harness']!=trial.HARNESS
                or doc['history']!=trial.HISTORY or doc['compiler']['flags']!=lut.FLAGS
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=710512
                or doc['compiler']['machine'].lower() not in ('aarch64','arm64')):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        previous=trial.old_inputs(loop.DB)
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown
        review={}
        def duration(arm):
            times={(k,action):t for action,_,k,t in arm['events']}
            batch=max(times[k,'publish'] for k in 'qrsuv')-times['q','put']
            wait=times['w','start']-times['w','put']
            return batch,wait
        for name,rows in doc['loads'].items():
            pairs=[]
            for row in rows:
                if not previous.isdisjoint(row['inputs'].values()):
                    return unknown
                first,second=(duration(row[k]) for k in row['order'].lower())
                pairs.append([second[i]-first[i] for i in (0,1)])
            review[name]=pairs
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('position',0,1,**checked,pins=pins,review=review,
                 basis='同配置 A/A，a 与 b 分别指 A 与 A′，图文独立准入4和1，各两个调度线程，共用图4文1工作池。'
                       '每类新输入50对，每组10对，组内奇数AB偶数BA。两轮历史共1000张与本轮500张摘要无重合。'
                       'review每对依次给出整批和文本排队的后执行减先执行纳秒数。整批从首图入队至五图全部发布。'
                       '第五图派发、开始时点相对首图入队。active和inflight为文本入队时计算中与未发布图片数。'
                       '保持缓冲复用、输入准备、校验和埋点次序，不归因到具体硬件或推断性能收益。')

def ahead(folder):
    from omni import capacity, local_search as lut, queued_cancel, segmented_text, text_route
    from omni import ahead as trial, natural as harness
    from omni.ahead_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('ahead',0,0,'预提交对照的指纹、时序或输入证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(harness.__file__))!=trial.HARNESS or doc['harness']!=trial.HARNESS
                or doc['history']!=trial.HISTORY or doc['compiler']['flags']!=lut.FLAGS
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=923771
                or doc['compiler']['machine'].lower() not in ('aarch64','arm64')):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        prior=trial.old_inputs(loop.DB/trial.PRIOR/'result.json')
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown
        review={}
        for name,rows in doc['loads'].items():
            if any(not prior.isdisjoint(row['inputs'].values()) for row in rows):
                return unknown
            def batch(arm):
                events=arm['events']
                return max(t for a,l,k,t in events if a=='publish' and l=='image')-events[0][-1]
            def wait(arm):
                t={step:ts for step,_,k,ts in arm['events'] if k=='w'}
                return t['start']-t['put']
            review[name]=dict(batch_delta_ns=[batch(row['a'])-batch(row['b']) for row in rows],
                              text_wait_ns={k:[wait(row[k]) for row in rows] for k in ('a','b')})
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError):
        return unknown
    return event('ahead',0,1,**checked,pins=pins,review=review,
                 basis='两臂均独立准入和两个调度线程，复用图4文1工作池。A图4文1准入，B图5文1。'
                       '两类各5组各10对，组内奇数AB偶数BA。新合成输入逐项与历史去重。'
                       'batch_delta_ns为从首图入队至五图全部发布用时的逐对A减B。文本从入队计至开始。'
                       '第五图派发和开始、最早一图算完的时点均相对首图入队，提前次数按各自轮次比较。'
                       'active为计算中图数，inflight为已入队未发布图数。全部轮次保留，核对FP32结果、调用及边界。'
                       '额外逻辑名额的内存与取消代价未测。仅计本机合成诊断。')

def natural(folder):
    from omni import capacity, local_search as lut, queued_cancel, segmented_text, text_route
    from omni.natural_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('natural',0,0,'查表指纹、时序或完整配对证据不足',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  source='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75',
                  binary=loop.digest(folder/'lookup.so'),table=lut.sha(bytes(lut.lookup_table())))
        if (doc['pins']!=pins or loop.digest(folder/'lookup.c')!=pins['source']
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(queued_cancel.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or doc['compiler']['function']!='unroll4' or doc['compiler']['seed']!=481330
                or doc['compiler']['flags']!=lut.FLAGS):
            return unknown
        payloads=list(queued_cancel.inputs(ns))[:6]
        if (''.join(p.request_id for p in payloads)!='qrsuvw'
                or [segmented_text.eligible(p.request) for p in payloads]!=[False]*5+[True]):
            return unknown
        checked=check(doc)
        if checked['verdict']=='undetermined':
            return unknown
        review={}
        for name,rows in doc['loads'].items():
            def wait_ns(arm):
                t={action:ts for action,_,key,ts in arm['events'] if key=='w'}
                return t['start']-t['put']
            delta=[wait_ns(p['a'])-wait_ns(p['b']) for p in rows]
            review[name]=dict(wait_delta_ns=delta,AB_wins=sum(d>0 for d in delta[::2]),
                              BA_wins=sum(d>0 for d in delta[1::2]),
                              all_before_start={k:sum(next(e[3] for e in p[k]['events'] if e[0]=='put' and e[2]=='w')
                                        <min(e[3] for e in p[k]['events'] if e[0]=='start' and e[1]=='image')
                                        for p in rows) for k in ('a','b')})
    except (OSError,IndexError,KeyError,TypeError,ValueError,AttributeError,StopIteration):
        return unknown
    return event('natural',0,1,**checked,pins=pins,review=review,
                 basis='本机自然结束，A 共享准入5，B 图4文1独立准入多一个调度线程。两组共用相同的图4文1线程池和四路展开C函数。'
                       '每波连续提交5图和文本。每类5组每组10对AB/BA交替，保留全部样本。差值为A减B的排队纳秒。'
                       '文本入队到开始和发布、图首入队到五图全部发布分别计时。early为文本发布先于最早图完成计算。'
                       'active为计算中的图，inflight为已入队未发布，all_before_start为文本到达时尚无图片开始。'
                       '逐图核对合成RGB的独立FP32参考输出摘要、边界、调用次数和顺序。仅计诊断证据。')

def processor_guard(folder):
    from omni import processor_reference as ref, text_route, queued_cancel as base, segmented_text
    from omni.processor_guard_check import verify as check
    unknown=event('processor-guard',0,0,'固定源码、请求归属或调用事件不足',verdict='undetermined')
    doc=load(folder/'result.json')
    if 'blocker' in doc:
        return unknown
    try:
        _,pins=ref.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        if (pins!=doc['pins'] or loop.digest(Path(base.__file__))!='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5'
                or loop.digest(Path(segmented_text.__file__))!='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a'):
            return unknown
        payloads=list(base.inputs(ns))[:6]
        expected={p.request_id:base.fingerprint(p) for p in payloads}
        if (doc['inputs']!={'control':expected,'candidate':expected}
                or ''.join(expected)!='qrsuvw' or [base.route(p) for p in payloads]!=['image']*5+['text']):
            return unknown
        trace=doc['trace']
        checked=check(trace)
        if checked['verdict']=='undetermined':
            return unknown
        # Reconstruct order independently, including positional and named arguments.
        args=[['synthetic prompt'],[['images',[['file:///synthetic/first','file:///synthetic/second']]],
                                    ['audios',None],['return_tensors','pt']]]
        if checked['verdict']=='supported' and trace['control']['calls']['q']!=[ref.digest(args)]:
            return unknown
        review={}
        for key in ('control','candidate'):
            arm=trace[key]
            summary={k:arm[k] for k in ('limits','workers','ownership','checks','calls','results','final','joined')}
            summary['order']=[' '.join(e) for e in arm['events']]
            review[key]=summary
    except (OSError,TypeError,ValueError,AttributeError,KeyError,IndexError):
        return unknown
    return event('processor-guard',0,1,**checked,pins=pins,review=review,
                 basis='两臂同一组图4文1，q在真实提示生成返回后取消，r在处理器探针已进入后取消。su正常，v后继图，w文本。'
                       'ownership 是锁内同一Future取消前处于挂起表且运行中、取消后移入取消集合且仍运行的四个判据。'
                       'guard检查当前请求的Future，skip提前返回。calls保存有序实参摘要，results为线程退出后实际取回的合成输出摘要。'
                       '仅核验调用，非生产吞吐或模型精度实验。')

def running_cancel(folder):
    from omni import capacity, text_route, segmented_text, queued_cancel as base
    from omni.running_cancel_check import verify as check
    unknown=event('running-cancel',0,0,'固定指纹、调度对照或工作线程证据不足',verdict='undetermined')
    doc=load(folder/'result.json')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pins=dict(version=source['version'],scheduler=source['fingerprint'],entry=text_route.PIN,
                  classifier='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a',
                  harness='60ab7a30d4ee78f4eeff7a9b4c53a4cfcf99f17c1508e2f5792edc1e836858d5')
        if (any(doc[k]!=v for k,v in pins.items())
                or loop.digest(Path(segmented_text.__file__))!=pins['classifier']
                or loop.digest(Path(base.__file__))!=pins['harness']):
            return unknown
        # Match the independently archived queued experiment's two fixture digests.
        hashes={'image':'a6f2afb3856223c1a16b9b8c9f653104b5d75aa58913814337bbcc3fff03808f',
                'text':'c091518020a91ec3a89a009e78490a026cc46828a148f768dfc3a8b0cddc949a'}
        paths={k:'text' if k in 'wy' else 'image' for k in 'qrsuvwxy'}
        expected={k:hashes[lane] for k,lane in paths.items()}
        if doc['inputs']!={'control':expected,'candidate':expected}:
            return unknown
        fixtures=list(base.inputs(ns))
        if ({p.request_id:base.fingerprint(p) for p in fixtures}!=expected
                or {p.request_id:base.route(p) for p in fixtures}!=paths):
            return unknown
        trace=doc['trace']
        checked=check(trace)
        if checked['verdict']=='undetermined':
            return unknown
        review={}
        for key in ('control','candidate'):
            arm=trace[key]
            summary={k:arm[k] for k in ('limits','workers','before','after','final','joined')}
            if 'freed' in arm:
                summary['freed']=arm['freed']
            summary['order']=[' '.join(e) for e in arm['events']]
            review[key]=summary
    except (OSError,TypeError,ValueError,AttributeError,KeyError,IndexError):
        return unknown
    return event('running-cancel',0,1,**checked,pins=pins,review=review,classifications=paths,
                 basis='固定两组输入摘要及真实分类器。qrsu 四图，v 第五图，w 短文本，xy 后继图文。'
                       'before、freed、after 均持调度锁，freed 在 abort 内通知释放名额时取样，after 在提交短文本前。'
                       'active 为仍在计算函数内的线程别名，running 仅含挂起表中执行中的 Future。'
                       'dispatch 是提交入口，after 可核对已登记的 Future，retire 是原完成回调返回，drain 为线程退出后实取结果。'
                       '只计普通 CPU 合成诊断证据。')

def queued_cancel(folder):
    from omni import capacity, text_route, segmented_text
    from omni.queued_cancel import inputs, fingerprint
    from omni.queued_cancel_check import verify as check
    unknown=event('queued-cancel',0,0,'固定源码、分类或取消事件证据不足',verdict='undetermined')
    doc=load(folder/'result.json')
    if 'blocker' in doc:
        return unknown
    try:
        _,source=capacity.sources(loop.ROOT)
        ns,_=text_route.reference(loop.ROOT)
        pin='40a54fe69aa147f6e480cf16201d15cfc9fe21f48f0b2602dc0fc1f4d292ef1a'
        if (doc['scheduler']!=source['fingerprint'] or doc['version']!=source['version']
                or doc['entry']!=text_route.PIN or doc['classifier']!=pin
                or loop.digest(Path(segmented_text.__file__))!=pin):
            return unknown
        fixtures=list(inputs(ns))
        if ''.join(p.request_id for p in fixtures)!='qrsuvwxy':
            return unknown
        digests={p.request_id:fingerprint(p) for p in fixtures}
        paths={p.request_id:('text' if segmented_text.eligible(p.request) else 'image') for p in fixtures}
        if (doc['inputs']!={'control':digests,'candidate':digests}
                or set(k for k,v in paths.items() if v=='text')!={'w','y'}
                or len(set(digests.values()))!=2):
            return unknown
        trace=doc['trace']
        checked=check(trace)
        if checked['verdict']=='undetermined':
            return unknown
        summary={}
        for arm,data in trace.items():
            summary[arm]={k:data[k] for k in ('limits','before','after','final','joined')}
            summary[arm]['order']=[' '.join(step) for step in data['events']]
    except (ValueError,TypeError,KeyError,OSError,AttributeError,IndexError):
        return unknown
    pins={k:doc[k] for k in ('version','scheduler','entry','classifier')}
    return event('queued-cancel',0,1,**checked,review=summary,pins=pins,classifications=paths,
                 basis='qrsu 四图保持占用，v 第五图，w 短文本，x 继任图，y 继任文。固定入口重建两组相同输入并逐项核对摘要。'
                       '实际阶段入口用 segmented_text.eligible 判队列。锁内快照，drop 为真实取消标记消费，publish 为出队列写入，'
                       'drain 为调度及工作线程退出后的实取结果。只计本机合成诊断证据。')

def segmented_text(folder):
    from omni.segments_trial import PIN, read_frozen, measure as replay, score, evidence
    unknown=event('segmented-text',0,0,'冻结数据、真实分支或独立复核不足',verdict='undetermined')
    doc=load(folder/'result.json')
    if doc.get('freeze_hash')!=PIN:
        return unknown
    try:
        frozen=read_frozen(folder/'segments_freeze.json')
        decisions=replay(loop.ROOT,frozen)
        if decisions!=doc['decisions']:
            return unknown
        checked=score(frozen,decisions)
    except (OSError,ValueError,KeyError,TypeError):
        return unknown
    def summary(name):
        group=checked[name]
        return (f"纯文本 {group['before_accepted']}→{group['after_accepted']}/{group['eligible']}，"
                f"误放 {len(group['violations'])} 例")
    reason='分段规则，原回归'+summary('regression')+'。独立留出'+summary('holdout')
    return event('segmented-text',0,1,reason,**checked,review=evidence(folder),
                 basis='冻结先于候选实现，回归和留出分开判定。按固定源码实际入口重放并核对原始请求摘要、真实模板实参及参照类别。只有两组均不漏放严格纯文本且不误放其他样本才支持。未测性能。')

def text_route(folder):
    import asyncio
    from omni.text_route import replay
    from omni.text_route_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('text-route',0,0,'分类参照或固定源码不完整',verdict='undetermined')
    if 'blocker' in doc:
        return unknown
    try:
        actual=asyncio.run(replay(loop.ROOT))
        if any(doc.get(k)!=v for k,v in actual.items()):
            return unknown
        checked=check(actual['rows'])
        bounds=actual['boundaries']
        if (set(bounds)!={'missing','null'} or bounds['missing']['template_arg']!=[]
                or bounds['null']['template_arg'] is not None):
            return unknown
        checked['boundary_checks']=bounds
        checked['ambiguous_count']=sum(row['ambiguous'] for row in actual['rows'])
        checked['routed_by_reference']={kind:sum(r['reference']==kind and r['lane']=='text'
                for r in actual['rows']) for kind in checked['by_reference']}
        checked['entry_functions']=sorted(actual['functions'])
    except (OSError,ValueError,TypeError,KeyError):
        return unknown
    if checked['verdict']=='undetermined':
        return unknown
    reason=(f"合成样本中明确纯文本获准 {checked['accepted']}/{checked['eligible']}，"
            f"误放 {len(checked['violations'])} 例")
    return event('text-route',0,1,reason,**checked,fingerprint=actual['fingerprint'],
                 basis='固定9份本地源码，逐一复算调度前请求字段与分支，截获真实模板的消息参数分别核验缺失和空值。提取真实入口execute和预处理preprocess_request、has_inline_media、normalize_message_contents，包含真实客户端构造的默认消息。在模板、分词、上传和内联媒体读取前截断，JSON字典列表和字符串不可能为原生数组。inline只证明进入有序内容分支。歧义检查覆盖无有效内容、额外参数和归一化忽略的字段。样本共用标识。仅为分支覆盖，未执行完整模型或推断实际流量。')

def split_admission(folder):
    from hashlib import sha256
    from omni.capacity import FILES, PIN
    from omni.split_admission_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('split-admission',0,0,'源码或分流事件未核实，证据不足',verdict='undetermined')
    try:
        source=doc['source']
        digests=source['hashes']
        if set(digests)!=set(FILES) or source['limit']!=4 or source['version']!='0.2.0':
            return unknown
        actual=sha256(b''.join(k.encode()+bytes(1)+bytes.fromhex(digests[k]) for k in FILES)).hexdigest()
        if actual!=PIN or source['fingerprint']!=PIN:
            return unknown
        checked=check(doc['trace'])
    except (KeyError,TypeError,ValueError):
        return unknown
    if checked['verdict']=='undetermined':
        return unknown
    reason=('第五图先到，准入前分流使文本在首图放行前完成，增加一个调度控制线程'
            if checked['verdict']=='supported' else '分流未通过事件顺序、任务完整性或线程预算检查')
    return event('split-admission',0,1,reason,**checked,version=source['version'],fingerprint=actual,
                 basis='固定指纹的真实 ThreadedSimpleScheduler。两组均为图片4加文本1工作线程，总准入5。先统一准入，再分流独立准入4和1。四图在途时文本池完成探针，再依次入队i4和t。锁内核实容量等待、四图运行及队列。early按首图放行前t的结果进输出队列裁决。positive要求仅放行i0后对应唤醒取件且i4开始，随后才放行其余图片。任务结果逐一核对，不用超时证明阻塞。仅计诊断分。')

def capacity(folder):
    from hashlib import sha256
    from omni.capacity import FILES, PIN
    from omni.capacity_check import verify as check
    doc=load(folder/'result.json')
    unknown=event('capacity',0,0,'源码或调度事件未核实，证据不足',verdict='undetermined')
    try:
        source=doc['source']
        digests=source['hashes']
        if set(digests)!=set(FILES) or source['limit']!=4 or source['version']!='0.2.0':
            return unknown
        actual=sha256(b''.join(k.encode()+bytes(1)+bytes.fromhex(digests[k]) for k in FILES)).hexdigest()
        if actual!=PIN or source['fingerprint']!=PIN:
            return unknown
        checked=check(doc['trace'])
    except (KeyError,TypeError,ValueError):
        return unknown
    if checked['verdict']=='undetermined':
        return unknown
    reason=('四图占满准入名额，独立文本执行器空闲时仍待一图完成'
            if checked['verdict']=='supported' else '独立执行器下短文本在图片释放前已开始')
    return event('capacity',0,1,reason,**checked,version=source['version'],fingerprint=actual,
                 basis='实跑固定指纹的 ThreadedSimpleScheduler，静态核对 MiniCPM-o 工厂配置为4。顺序为共享5线程、图片4加文本1线程。每组四图启动且未释放时在文本池实际完成探针，随后提交文本。blocked 表示观察到容量条件等待，锁内核实四图未完成、文本仍排队。early 为首图放行前文本已开始。positive 为仅放行首图，待其结束后容量唤醒、取件、文本启动并完成，再放行其余图片。超时不给证据分，不推断服务性能。')

def parallel_parts(folder):
    from omni.parallel_parts import SOURCE, read_trace
    from omni.parallel_parts_check import verify as check_parts
    verify(loop.DB/SOURCE)
    checked=check_parts(read_trace(loop.DB),load(folder/'parts.json'))
    reason={'refuted':'至少一类目标负载不支持最慢线程与典型线程差距扩大贡献过半',
            'undetermined':'线程差距的贡献未通过稳健性检查',
            'supported':'两类负载的时延增量均以线程差距扩大为主'}[checked['verdict']]
    return event('arm64/parallel-parts',0,1,reason,**checked,source=SOURCE,
                 basis='冻结计时。数组依次为整批W、四线程时长中位数M、最长减中位数L、整批减最长R。2300批均核对 W=M+L+R 和 R 的上下界。每对先取每侧重复均值再求B减A。汇总是差值之和，单位ns。目标7tiles和wide均须 W增量>0 且 2L增量−W增量>0。按1微秒共同量化区间，n对两项误差界分别为2000n和10000n纳秒。零读数不表示无开销。不加性能分。')

def parallel_lut(folder):
    from omni.parallel_lut_check import verify as check_lut
    doc=load(folder/'pairs.json')
    loop.check(loop.digest(folder/'lookup.c')==doc['source_sha256'],'unexpected LUT source')
    checked=check_lut(doc)
    utility=checked.pop('utility')
    reason=('四线程共同区间缺失，证据不足' if checked['verdict']=='undetermined' else
            '输出或哨兵校验失败' if not checked['output_verified'] else
            '四线程全部负载通过' if utility>0 else '四线程出现稳定回退' if utility<0 else
            '四线程未确认全部负载的稳定优势')
    return event(doc['arch']+'/parallel-3-vs-4',utility,1,reason,**checked,
                 os=doc['os'],affinity=doc['affinity'],
                 basis='四线程独立输入输出，C 源码哈希与单线程相同。AB/BA 交替，5组各10对。空载与两版预热不计入。每批放行到最后完成，各侧重复批取均值，逐对取降幅中位数。每批以最早结束减最晚开始检查共同区间，任一不为正则证据不足，不给性能分。逐负载至少40胜且降幅大于3倍MAD才通过，任一负载至多10胜且降幅小于负3倍MAD为稳定回退。')

def entry_binding(folder):
    from omni.entry_binding_check import verify as check_entries
    checked=check_entries(load(folder/'result.json'))
    return event('entry-binding',0,1,'仅核对合成任务归属与独立入口的检测能力，无性能分',**checked,
                 control='每轮同批四图的时间区间、原四标记与加入口核对三种方法。23个非恒等置换各一次。另测旧请求、旧入口时间、阶段入口过晚、调用入口过早、轮次不符。首尾两轮为正常任务。',
                 validated='四标记取上下文，两个实际入口从独立传递的请求及图像参数取身份。计分器按驱动线程与输入逐项复核。新算法和基线均不读取驱动真值。若入口与标记共同错配，两路自洽不能证明真实归属。')

def trace_binding(folder):
    from omni.trace_binding_check import verify as check_trace
    verified=check_trace(load(folder/'result.json'))
    return event('trace-binding',0,1,'本机合成事件归属核查，未测性能或部署收益',**verified,
                 control='相同调用的原始起止只看时间区间。四图重叠，图像处理按顺序进入、逆序退出。八类异常依次为跨线程、请求互换、漏记、重复、异常退出、复用线程的旧请求、进程错配、线程时钟倒退。',
                 validated='独立输入闭包记录处理器实际起止、身份及双时钟。逐调用核对顺序及嵌套，检查异常后的上下文清理。临时加载现有 N 分支包装，设备与处理器为替身。')

def call_bounds(folder):
    from omni.call_bounds_check import verify as check_bounds
    base=loop.ROOT.parent/'tests/omni_gil/size16'
    unknown=event('call-bounds',0,0,'计时、源码或完整匹配不足',verdict='undetermined')
    logs=_mixed_inputs()
    if logs is None:
        return unknown
    try:
        refs=load(loop.DB/'1216-omni/source.json')
        if any(loop.digest(base/k)!=refs[k] for k in ('E/affinity14.py','A/norm_live.py','A/adapter.py')):
            return unknown
    except (OSError,ValueError,KeyError,TypeError):
        return unknown
    checked=check_bounds(*logs,load(folder/'result.json'))
    if checked is None:
        return unknown
    return event('call-bounds',0,1,'仅为同步同线程嵌套条件下的可行范围，不计性能收益',**checked,
                 basis='逐轮为完整匹配数和四图调用内差额总和的上下界 ns。八轮合计除32得每图均值。相对原版变化取本组下界减原版上界，反向求上界。整段反例沿用线程 CPU 判据。',
                 validated='本地复核原始96图、外层双时钟及包装源码。穷举四图包含匹配，用整段差额在调用内外分配独立复算。调用缺请求和线程标识、内部线程时钟。历史调度器与模型处理器版本不全，无法证实同线程。时钟先后采样。')

def thread_clock(folder):
    from omni.thread_clock_check import verify as check_clocks
    logs=_mixed_inputs()
    checked=check_clocks(*logs,load(folder/'result.json')) if logs is not None else None
    if checked is None:
        return event('thread-clock',0,0,'阶段计时或来源未通过复核',verdict='undetermined')
    return event('thread-clock',0,1,'分解预处理墙钟时长，未测设备执行或部署收益',**checked,
                 basis='三列依次为预处理墙钟、当前工作线程 CPU 时间和两者之差。逐轮为四图合计 ns，组计与相对原版变化为八轮合计 ns，按轮等权，每图均值分别除 4 和 32。反例轮次从 1 计，相对原版组均值。',
                 validated='核对采集源码与计时清单。三组各八轮七图块四并发，96 图按请求关联，起止同 PID 和原生 TID，两个时钟各自作差。两次读取非原子，线程 CPU 单调且各图增量为正并不超过墙钟。')

def image_call(folder):
    from omni.image_call_check import verify as check_calls
    unknown=event('image-call',0,0,'计时来源或混跑任务覆盖不足',verdict='undetermined')
    logs=_mixed_inputs()
    if logs is None:
        return unknown
    raw,stages=logs
    checked=check_calls(raw,stages,load(folder/'result.json'))
    if checked is None:
        return unknown
    return event('image-call',0,1,'主机预处理按轮分解，未归因到设备',**checked,
                 basis='逐轮列为预处理P、图像调用C、其余R、匹配数。前三项为四图合计纳秒，均值除4。组总和及相对原版变化除32。调用包含像素取值、结果检查和打开日志文件。',
                 validated='历史脚本及混跑日志摘要、独立计时清单、单调时钟纳秒、36批不重叠。每组八轮各四次调用、7图块，N和A为CPU，E为device_lut且输出NPU。四调用并发，排除文本，核对存在完整嵌套匹配，不指定逐图对应。')

def wave_images(folder):
    from omni.wave_images_check import verify as check_images
    src=loop.ROOT.parent/'tests/omni_gil/size16/E'
    manifest=loop.DB/'1216-omni/source.json'
    files=[src/'mixed.raw',src/'mixed.stages']
    unknown=event('wave-images',0,0,'历史时序核验不足，不计算贡献',verdict='undetermined')
    if not all(p.is_file() for p in [*files,manifest]):
        return unknown
    hashes=load(manifest)
    if any(loop.digest(p)!=hashes.get('E/'+p.name) for p in files):
        return unknown
    checked=check_images(*(p.read_text() for p in files),load(folder/'result.json'))
    if checked is None:
        return unknown
    return event('wave-images',0,1,'仅核对四图及剔除最先结束者后的历史时长，未验证性能收益',
                 **checked,validated='两档摘要、任务唯一、线程一致、派发时四图并发、并列剔除上下界均复核',
                 basis='每轮四图和剩余三图的时长总和以 ns 计。各组按轮等权，八轮合计分别除以 32 和 24 得到每图均值。非正轮次以原版组均值为参照。主机墙钟区间可能包含等待，不能当作 CPU 用时或请求时延。')

def first_image(folder):
    from omni.first_image_check import verify as check_phase
    src=loop.ROOT.parent/'tests/omni_gil/size16/E'
    manifest=loop.DB/'1216-omni/source.json'
    files=[src/'mixed.raw',src/'mixed.stages']
    unknown=event('first-image',0,0,'历史时序核验不足，不计算贡献',verdict='undetermined')
    if not all(p.is_file() for p in [*files,manifest]):
        return unknown
    hashes=load(manifest)
    if any(loop.digest(p)!=hashes.get('E/'+p.name) for p in files):
        return unknown
    checked=check_phase(*(p.read_text() for p in files),load(folder/'result.json'))
    if checked is None:
        return unknown
    return event('first-image',0,1,'仅分解原派发与图片预处理时间差，不计性能收益',
                 **checked,validated='源文件摘要、四图线程唯一、同任务起止同线程、原派发在四图区间内、并列图开始一致、逐轮恒等式均通过',
                 basis='逐轮三列依次为 F−B、D−B、F−D。其余 ns 均为八轮合计。相对 N 有符号变化 T=P+S，P 为图片时长变化，S 为派发间隔变化的相反数，正值表示等待增加。T≤0 不计算比例。')

def handoff(folder):
    from omni.handoff_check import verify as check_intervals
    src=loop.ROOT.parent/'tests/omni_gil/size16/E'
    manifest=loop.DB/'1216-omni/source.json'
    files=[src/'mixed.raw',src/'mixed.stages']
    if not all(p.is_file() for p in [*files,manifest]):
        return event('handoff',0,0,'缺少历史时序或摘要',verdict='undetermined')
    hashes=load(manifest)
    loop.check(all(loop.digest(p)==hashes.get('E/'+p.name) for p in files),'historical evidence drift')
    groups,verdict=check_intervals(*(p.read_text() for p in files),load(folder/'result.json'))
    return event('handoff',0,int(verdict!='undetermined'),'历史图文混跑等待分解，不计性能收益',
                 verdict=verdict,groups=groups,
                 basis='原派发。wait_ns、first_ns、q_ns、h_ns、residual_ns 均为八轮合计，等待=首图等待+Q，Q=H+残差。')

def compare_short(folder):
    from omni.short_layout import verify
    doc=load(folder/'pairs.json')
    dump=folder/'lookup.s'
    loop.check(loop.digest(dump)==doc['compiler']['disassembly_sha256'],'disassembly mismatch')
    verify(dump.read_text(),doc['compiler']['live'])
    lengths=(12,48,192,768,3072)
    for block in doc['blocks']:
        for n in lengths:
            group=block['raw'][str(n)]
            loop.check(group['repeats']==(2_000_000+n-1)//n,'wrong repeat count')
    result=_paired_50(doc,'short4','short3','short-str-3-vs-4',34051,
                      {str(n):[n] for n in lengths})
    result['hypothesis_supported'] &= all(n>=40 for n in result['wins'].values())
    result.update(disassembly_verified=True,loop_mod64=[0,0],stores='one STR per scalar',
                  scalar_lengths=list(lengths),tail_elements=0,output_guards=True)
    return _block_stats(doc,result)

def compare_alignment(folder):
    from omni.entry_layout import verify
    doc=load(folder/'pairs.json')
    dump=folder/'lookup.s'
    loop.check(loop.digest(dump)==doc['compiler']['disassembly_sha256'],'disassembly mismatch')
    verify(dump.read_text(),doc['compiler']['live'])
    tails=doc['tails']
    loop.check([x['n'] for x in tails]==[*range(13),255,256,257,258,259]
               and all(x['verified']==['baseline','aligned'] for x in tails),'wrong alignment tails')
    result=_paired_50(doc,'off32','aligned','entry64-vs-32',64021)
    result.update(tail_checks=len(tails),disassembly_verified=True,identical_loop_bytes=64,
                  stores='2 STP',entry_mod64=[32,0],entry_spacing=256,same_page=True,
                  padding_executed=False,shared_buffers=True,unroll=4)
    return _block_stats(doc,result)

def compare_stores(folder):
    from omni.store_check import verify
    doc=load(folder/'pairs.json')
    dump=folder/'lookup.s'
    loop.check(loop.digest(dump)==doc['compiler']['disassembly_sha256'],'disassembly mismatch')
    verify(dump.read_text())
    tails=doc['tails']
    loop.check([x['n'] for x in tails]==[*range(13),255,256,257,258,259]
               and all(x['verified']==['baseline','stp4'] for x in tails),'wrong store tails')
    result=_paired_50(doc,'str4','stp4','stp-vs-str',44021)
    result.update(tail_checks=len(tails),disassembly_verified=True,store_bytes=16,
                  stores=['4 STR','2 STP'],loop_alignment=64)
    return _block_stats(doc,result)

def _block_stats(doc,result):
    result['block_stats']={}
    for k in result['wins']:
        stats=[]
        for block in doc['blocks']:
            pairs=block['raw'][k]['pairs'][result['candidate']]
            vals=[100*(1-p['b']/p['a']) for p in pairs]
            m=median(vals)
            stats.append(dict(gain_pct=round(m,3),mad_pct=round(median(abs(v-m) for v in vals),3),
                              wins=sum(v>0 for v in vals)))
        result['block_stats'][k]=stats
    return result

def _against_four(doc,width,seed):
    return _paired_50(doc,'unroll4',f'unroll{width}',f'{width}-vs-4',seed)

def _paired_50(doc,reference,candidate,topic,seed,lengths=None):
    """Recompute all gains from paired times. Keep the existing 80% and 3 MAD gates."""
    loop.check(doc['arch'] in ('arm64','aarch64') and doc['threads']==1
               and doc['affinity']=='default','unexpected test environment')
    loop.check((doc['baseline'],doc['candidate'])==(reference,candidate),'wrong comparison')
    blocks=doc['blocks']
    loop.check([b['seed'] for b in blocks]==list(range(seed,seed+5)),'unpaired seeds')
    shapes={'224':[224**2], '448':[448**2], '7tiles':[546*364]+[448**2]*6,
            '672':[672**2], 'wide':[1600*400]}
    if lengths is None:
        lengths={k:[3*n for n in pixels] for k,pixels in shapes.items()}
    gains,spread,wins,control_ns,trial_ns={},{},{},{},{}
    for shape,sizes in lengths.items():
        pairs=[]
        for block in blocks:
            group=block['raw'][shape]
            tiles=group['tiles']
            loop.check([t['n'] for t in tiles]==sizes,'wrong tile sizes')
            loop.check(all(t['verified']==['baseline',candidate] for t in tiles),'unverified output')
            part=group['pairs'][candidate]
            assess(part)
            pairs.extend(part)
        loop.check(len(pairs)==50,'requires 50 pairs per load')
        values=[100*(1-p['b']/p['a']) for p in pairs]
        gains[shape]=m=median(values)
        spread[shape]=median(abs(x-m) for x in values)
        wins[shape]=sum(x>0 for x in values)
        control_ns[shape]=round(median(p['a'] for p in pairs),2)
        trial_ns[shape]=round(median(p['b'] for p in pairs),2)
    bad=any(wins[k]<=10 and gains[k]<-3*spread[k] for k in lengths)
    good=all(wins[k]>=40 and gains[k]>3*spread[k] for k in lengths)
    label='出现稳定回退' if bad else '全部负载通过' if good else '未确认全部负载的稳定优势'
    return event(doc['arch']+'/'+topic,-3 if bad else 2 if good else 0,1,label,
                 gain_pct={k:round(v,3) for k,v in gains.items()},
                 mad_pct={k:round(v,3) for k,v in spread.items()},wins=wins,
                 hypothesis_supported=all(v>0 for v in gains.values()),
                 reference=reference,candidate=candidate,pairs_per_load=50,
                 output_verified=True,blocks=len(blocks),os=doc['os'],threads=1,
                 affinity=doc['affinity'],median_a_ns=control_ns,median_b_ns=trial_ns)

def fifo_order(doc):
    """Check every wait using absolute completion times, then a histogram quantile."""
    from collections import Counter
    loop.check(doc['initial_wait_ns']==0 and doc['include_anchor'] is False
               and doc['service_ns']==8_000_000 and doc['periods']==1000
               and doc['quantile']=='nearest-rank','wrong FIFO controls')
    names=('alternating','clustered')
    loop.check(set(doc['groups'])==set(names),'missing FIFO group')
    summaries={}
    for name in names:
        g=doc['groups'][name]
        pattern=g['pattern_ns']
        loop.check(len(pattern)==16 and len(g['wait_ns'])==16000,'wrong FIFO sample count')
        arrival,free=0,8_000_000
        hist=Counter()
        for i,wait in enumerate(g['wait_ns']):
            gap=pattern[i%16]
            short=(i%2==0 if name=='alternating' else i%16<8)
            loop.check(type(gap) is int and gap==(4_000_000 if short else 16_000_000),'wrong gap order')
            arrival+=gap
            start=max(free,arrival)
            loop.check(type(wait) is int and wait==start-arrival,'FIFO wait mismatch')
            hist[wait]+=1
            free=start+8_000_000
        loop.check(arrival==160_000_000_000,'wrong time span')
        count=0
        for t in sorted(hist):
            count+=hist[t]
            if count>=15200:
                break
        loop.check(type(g['p95_ns']) is int and t==g['p95_ns'],'incorrect FIFO P95')
        summaries[name]=dict(p95_ns=t,span_ns=arrival,histogram_ns={str(k):hist[k] for k in sorted(hist)})
    delta=summaries['clustered']['p95_ns']-summaries['alternating']['p95_ns']
    return event('fifo-order',0,1,'仅验证合成单队列的到达顺序效应，不计性能收益',
                 groups=summaries,delta_ns=delta,hypothesis_supported=delta>0,
                 count_per_group=16000,rank=15200,service_ns=8000000,
                 anchor='零时刻空队列接收首请求，首请求不计分，跨周期不重置')

def measure(folder,r):
    name=r.get('name','')
    if r.get('kind')=='github-cpu':
        return github(folder,'aarch64')+github(folder,'x86_64')
    if r.get('kind')=='online':
        if not all((folder/k).exists() for k in ('mixed.raw','bench.json','exit.code')) or (folder/'exit.code').read_text().strip()!='0':
            return [event('npu/batch',0,0,'采集未完成，等待复核')]
        return [service(evaluate(load(folder/'bench.json'),[json.loads(l) for l in (folder/'mixed.raw').read_text().splitlines()]))]
    if r.get('kind')!='codex':
        return []
    if r.get('error'):
        return [event(name,-1,0,'执行异常，先修复')]
    if name=='tilecall':
        return [tilecall(folder)]
    if name=='fresh':
        return [fresh(folder)]
    if name=='defer':
        return [defer(folder)]
    if name=='dispatch':
        return [dispatch(folder)]
    if name=='startup':
        return [startup(folder)]
    if name=='position':
        return [position(folder)]
    if name=='ahead':
        return [ahead(folder)]
    if name=='natural':
        return [natural(folder)]
    if name=='processor-guard':
        return [processor_guard(folder)]
    if name=='running-cancel':
        return [running_cancel(folder)]
    if name=='queued-cancel':
        return [queued_cancel(folder)]
    if name=='segmented-text':
        return [segmented_text(folder)]
    if name=='text-route':
        return [text_route(folder)]
    if name=='split-admission':
        return [split_admission(folder)]
    if name=='capacity':
        return [capacity(folder)]
    if name=='parallel-parts':
        return [parallel_parts(folder)]
    if name=='parallel-lut':
        return [parallel_lut(folder)]
    if name=='entry-binding':
        return [entry_binding(folder)]
    if name=='trace-binding':
        return [trace_binding(folder)]
    if name=='call-bounds':
        return [call_bounds(folder)]
    if name=='thread-clock':
        return [thread_clock(folder)]
    if name=='image-call':
        return [image_call(folder)]
    if name=='wave-images':
        return [wave_images(folder)]
    if name=='first-image':
        return [first_image(folder)]
    if name=='handoff':
        return [handoff(folder)]
    if name=='fifo-order':
        return [fifo_order(load(folder/'fifo.json'))]
    if name=='short-str-3-vs-4':
        return [compare_short(folder)]
    if name=='entry64-vs-32':
        return [compare_alignment(folder)]
    if name=='stp-vs-str':
        return [compare_stores(folder)]
    if name=='3-vs-4':
        return [compare_three(load(folder/'pairs.json'))]
    if name=='8-vs-4':
        return [compare_eight(load(folder/'pairs.json'))]
    if name=='4-vs-2':
        return [compare_unroll(load(folder/'pairs.json'))]
    if name=='pair-table':
        return [micro(name,load(folder/'holdout.json')['raw'],'packed')]
    doc=load(folder/'result.json')
    if name=='jitter':
        from offline import thread_evidence
        src=loop.ROOT.parent/'tests/omni_gil/size16/E'
        if not src.is_dir():
            return [event(name,0,0,'无原始日志')]
        history=thread_evidence((src/'mixed.raw').read_text(),(src/'mixed.stages').read_text())
        means={}
        for tag in 'NAE':
            g=doc['groups'][tag]
            ds=[round(history[tag]['rounds'][i]['first_end_ms']*1e6) for i in range(8)]
            loop.check(len(g['pairs'])==history[tag]['n']==8,'round mismatch')
            for d,r in zip(ds,g['pairs']):
                loop.check(r['signed_ns']==d and r['control']==[max(d,0)]*2 and
                           r['jitter']==[max(d+60000000,0),max(d-60000000,0)],'scenario mismatch')
            delta=sum(max(0,60000000-abs(d)) for d in ds)
            total=2*sum(max(d,0) for d in ds)
            loop.check(g['delta_ns']==delta and g['crossings']==sum(abs(d)<60000000 for d in ds),'clipping mismatch')
            for field,value,offset in [('control',total,0),('jitter',total+delta,60000000)]:
                loop.check(g[field]==dict(sum_ns=value,mean_ms=value/16e6,max_ms=max(0,max(ds)+offset)/1e6),'summary mismatch')
            means[tag]=dict(delta_sum_ns=delta,crossings=g['crossings'],fixed_ms=total/16e6,jitter_ms=(total+delta)/16e6)
        loop.check(doc['supported']==(means['A']['delta_sum_ns']>0 and means['E']['delta_sum_ns']==0),'wrong conclusion')
        return [event(name,0,1,'整数纳秒逐轮复算通过，仅限冻结时序',groups=means)]
    if name=='pair-locality':
        ratios=[]
        for row in doc['rows']:
            med={k:assess(v)['b_ns_median'] for k,v in row['pairs'].items()}
            ratios.append(round(100*(1-med['256']/med['65536']),2))
        loop.check(len(ratios)==2,'missing repetition')
        return [event(name,0,1,'仅为合成输入顺序的敏感性分析',reduction_pct=ratios)]
    if name=='arrival' and doc['state']=='ok':
        from omni.arrival import analyze
        src=loop.ROOT.parent/'tests/omni_gil/size16/E'
        if not src.exists():
            return [event(name,0,0,'无原始日志')]
        actual=analyze(src,loop.DB/'1216-omni/source.json')
        loop.check(actual['groups']==doc['groups'],'arrival evidence mismatch')
        return [event(name,0,1,'固定时序反事实，不能计入 TTFT 收益',
                      wait_ms={g:v['offsets']['60']['mean_ms'] for g,v in doc['groups'].items()})]
    return [event(name,0,0,'需独立复算适配器，禁止自行申报收益')]

def ledger(db):
    rows=[]
    seen=set()
    for p in sorted(db.glob('*/record.json')):
        r=load(p)
        if r.get('kind') not in ('online','codex','github-cpu'):
            continue
        verify(p.parent)
        identity=r.get('trial_key') or r.get('commit') or r.get('protocol') or p.parent.name
        if identity in seen:
            continue
        seen.add(identity)
        for item in measure(p.parent,r):
            rows.append(dict(run=p.parent.name,**item))
    totals=defaultdict(int)
    for item in rows:
        totals[item['topic']]+=item['reward']-item['punish']
    # Diagnostic progress can earn one credit per direction. Never offset a regression.
    for topic in totals:
        if totals[topic]==0:
            totals[topic]=max(x['evidence'] for x in rows if x['topic']==topic)
    return dict(version=VERSION,events=rows,priority=dict(totals),auto_promote=False)

def render(data):
    rows=['# RSI 研究反馈','','仅用于选题，数值不代表性能百分比。惩罚列记录扣分绝对值。','',
          '|实验方向|奖励|惩罚|证据分|依据|','|---|---:|---:|---:|---|']
    for x in data['events']:
        rows.append(f"|[{x['topic']}](../archive/{x['run']}/record.json)|{x['reward']}|{x['punish']}|{x['evidence']}|{x['reason']}|")
    return '\n'.join(rows)+'\n'
