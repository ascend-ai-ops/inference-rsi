"""Bounded Codex turn: resume hardware work, or execute the next untested hypothesis."""
import argparse
import os
from pathlib import Path

import cycle
import council
import feedback
import loop
import report

# Local reviewed code only. A changed hypothesis needs its own test and evidence.
LINKS={'tilecall':'arrival','fresh':'arrival','defer':'arrival','dispatch':'arrival','startup':'arrival','position':'arrival','ahead':'arrival','natural':'arrival','processor-guard':'arrival','running-cancel':'arrival','queued-cancel':'arrival','segmented-text':'arrival','text-route':'arrival','split-admission':'arrival','capacity':'arrival','parallel-parts':'arm64/3-vs-4','parallel-lut':'arm64/3-vs-4','entry-binding':'arrival','trace-binding':'arrival','call-bounds':'arrival','thread-clock':'arrival','image-call':'arrival','wave-images':'arrival','first-image':'arrival','handoff':'arrival','short-str-3-vs-4':'arm64/3-vs-4','entry64-vs-32':'aarch64/unroll4','stp-vs-str':'aarch64/unroll4','3-vs-4':'aarch64/unroll4','fifo-order':'arrival','8-vs-4':'aarch64/unroll4','jitter':'arrival','4-vs-2':'aarch64/unroll4'}
TRIALS=[
    ('tilecall','CPU 查表每图从七次跨语言调用合成一次，能否缩短整批时延且不增加文本等待？','tilecall',('tilecall_check.py','fresh.py','fresh_check.py','defer.py','defer_check.py','position.py','position_check.py','ahead_check.py','natural.py','natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('fresh','相邻两对同配置测量使用全新图片，第二对的启动绝对差是否仍会缩小？','fresh',('fresh_check.py','defer.py','defer_check.py','position.py','position_check.py','ahead_check.py','natural.py','natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('defer','延后首次输出校验能否减小两次图片派发至计算开始的时长差异？','defer',('defer_check.py','position.py','position_check.py','ahead_check.py','natural.py','natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('dispatch','同配置七图块 A/A 两种顺序中，启动前净差是否均主要出现在首次图片派发标记之后？','dispatch',('dispatch_check.py','startup.py','startup_check.py','position_check.py','ahead_check.py','natural_check.py')),
    ('startup','同配置 A/A 的七图块整批净时差是否主要出现在第一张图开始计算前？','startup',('startup_check.py','position_check.py','ahead_check.py','natural_check.py')),
    ('position','两侧均为图4文1时，七图块的五图整批用时是否仍和执行顺序有关？','position',('position_check.py','ahead_check.py','natural.py','natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('ahead','独立准入仅多放一个图片任务，能否缩短五图整批且不增加短文本排队？','ahead',('ahead_check.py','natural.py','natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('natural','五图自然完成 C 查表时，独立准入能否稳定缩短短文本排队？','natural',('natural_check.py','local_search.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('processor-guard','处理器调用前检查一次取消状态，能否跳过已取消图片并保留正常请求行为？','processor_guard',('processor_guard_check.py','processor_reference.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('running-cancel','取消运行中的首图能否提前派发第五图，何时才有线程执行它？','running_cancel',('running_cancel_check.py','queued_cancel.py','queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('queued-cancel','图文分流后取消仍排队的第五图，能否避免执行和发布、保留短文本抢先完成并回收占用？','queued_cancel',('queued_cancel_check.py','capacity.py','segmented_text.py','text_route.py','text_route_check.py')),
    ('segmented-text','严格纯文字分段能补齐旧回归并在独立留出上零误放吗？','segments_trial',('segmented_text.py','segments_protocol.py','segments_holdout.py','segments_check.py','text_route.py','text_route_check.py','route_evidence.py')),
    ('text-route','仅凭调度器可见字段能否保守识别纯文本，避免媒体任务进入专用队列？','text_route',('text_route_check.py',)),
    ('split-admission','第五图先到时，准入前分流能使文本在首图放行前完成吗？','split_admission',('split_admission_check.py','capacity.py')),
    ('capacity','共享四个准入名额时，独立空闲文本线程仍要等图片完成吗？','capacity',('capacity_check.py',)),
    ('parallel-parts','七图块与宽图时延增量是否均有一半以上来自最慢线程与典型线程差距扩大？','parallel_parts',('parallel_parts_check.py','parallel_lut_check.py')),
    ('parallel-lut','普通 ARM64 四线程下，三路查表相对四路能稳定缩短五类负载的四图整批时延吗？','parallel_lut',('parallel_lut_check.py','parallel_gate.c','local_search.py')),
    ('entry-binding','独立入口记录能识别四标记同步置换的整组错配吗？','entry_binding',('entry_binding_check.py','trace_binding.py','runtime/live_switch.py')),
    ('trace-binding','合成四图并发时，诊断插桩能否正确关联调用并拒绝八类错误证据？','trace_binding',('trace_binding_check.py','runtime/live_switch.py')),
    ('call-bounds','假设同步同线程嵌套，E 相对 N 的图像调用内墙钟差额是否必然增加？','call_bounds',('call_bounds_check.py','thread_clock.py','thread_clock_check.py','image_call.py','image_call_check.py','wave_images.py','wave_images_check.py','handoff.py','handoff_check.py')),
    ('thread-clock','混跑时 E 相对 N 增加的预处理时长中，墙钟差额增量超过线程 CPU 增量吗？','thread_clock',('thread_clock_check.py','image_call.py','image_call_check.py','wave_images.py','wave_images_check.py','handoff.py','handoff_check.py')),
    ('image-call','混跑时 E 相对 N 的图像调用时长增量超过预处理其余部分的增量吗？','image_call',('image_call_check.py','wave_images.py','wave_images_check.py','handoff.py','handoff_check.py')),
    ('wave-images','E 相对原版在四图和剔除最先结束者后的三图上，组均预处理时长均增加吗？','wave_images',('wave_images_check.py','handoff.py','handoff_check.py')),
    ('first-image','E 相对 N 的首图等待增量中，预处理区间增长是否占一半以上？','first_image',('first_image_check.py','handoff.py','handoff_check.py')),
    ('handoff','短文本复用线程较晚结束的间隔在三组首图结束后等待中均超过一半吗？','handoff',('handoff_check.py',)),
    ('short-str-3-vs-4','固定 STR 写回和入口对齐，短输入三路查表均比四路稳定更快吗？','short_unroll',('short_layout.py','local_search.py')),
    ('entry64-vs-32','四路 STP 循环入口按 64 字节对齐比偏移 32 字节更快吗？','entry_alignment',('entry_layout.py','local_search.py')),
    ('stp-vs-str','固定四路查表，成对写回在五种负载上均比单值写回快吗？','store_pair',('store_check.py','local_search.py')),
    ('3-vs-4','三路查表展开在五种负载上均优于四路吗？','three_compare',('local_search.py',)),
    ('fifo-order','固定服务时间和间隔集合，短间隔聚集是否增加模拟 FIFO 等待 P95？','fifo_order',()),
    ('8-vs-4','八路查表展开在五种负载上均优于四路吗？','eight_compare',('local_search.py',)),
    ('jitter','等均值 ±60 ms 抖动是否增大 A 的平均等待下界，同时 E 均值不变？','jitter',()),
    ('4-vs-2','四路查表展开在五种负载上均优于两路吗？','unroll_compare',('local_search.py',)),
    ('pair-table','双值联合查表能否用 512 KiB 表换取更低的查表时延？','pair_table',('local_search.py',)),
    ("pair-locality","同一索引集合按表项分组是否降低双值查表时延？","locality",("pair_table.py","local_search.py")),
    ("arrival","固定图像处理时序，短文本晚派发 60 ms 能否等到空闲线程？","arrival",("../offline.py",)),
]
def pending(trials,root,db,priority=None):
    priority=priority or {}
    trials=sorted(trials,key=lambda t:-priority.get(LINKS.get(t[0],t[0]),0))
    known={cycle.read(p).get('trial_key') for p in db.glob('*/record.json')}
    for name,hyp,script,deps in trials:
        files=[root/'omni'/f for f in (script+'.py',*deps)]
        if name=='dispatch':
            from omni import startup, dispatch
            inputs=[db/source/k for source in (startup.SOURCE,dispatch.SOURCE) for k in ('manifest.json','result.json')]
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        elif name=='startup':
            from omni.startup import SOURCE
            inputs=[db/SOURCE/k for k in ('manifest.json','result.json')]
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        elif name in ('queued-cancel','running-cancel','processor-guard','natural','ahead','position','defer','fresh','tilecall'):
            from omni import capacity, text_route
            sources=set(capacity.FILES+text_route.FILES)
            if name=='processor-guard':
                from omni.processor_reference import FILES
                sources.update(FILES)
            inputs=[capacity.source_dir(root)/k for k in sorted(sources)]
            if name=='tilecall':
                from omni.tilecall import HISTORY
                inputs.extend(db/key/'result.json' for key in HISTORY)
            if name=='fresh':
                from omni.fresh import HISTORY
                inputs.extend(db/key/'result.json' for key in HISTORY)
            if name=='defer':
                from omni.defer import HISTORY
                inputs.extend(db/key/'result.json' for key in HISTORY)
            if name=='position':
                from omni.position import HISTORY
                inputs.extend(db/key/'result.json' for key in HISTORY)
            if name=='ahead':
                from omni.ahead import PRIOR
                inputs.append(db/PRIOR/'result.json')
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        elif name in ('text-route','segmented-text'):
            from omni.text_route import FILES, location
            inputs=[location(root)/k for k in FILES]
            if name=='segmented-text':
                from omni.segments_trial import frozen_path
                from omni.segments_protocol import BASE, FAILURE
                inputs.extend([frozen_path(root),db/BASE/'result.json',db/FAILURE/'result.json'])
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        elif name in ('capacity','split-admission'):
            from omni.capacity import FILES, source_dir
            inputs=[source_dir(root)/k for k in FILES]
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        elif name=='parallel-parts':
            from omni.parallel_parts import SOURCE
            source=db/SOURCE/'pairs.json'
            if not source.is_file():
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files),loop.digest(source)])
        elif name in ('arrival','jitter','handoff','first-image','wave-images','image-call','thread-clock','call-bounds'):
            evidence=root.parent/'tests/omni_gil/size16/E'
            inputs=[evidence/'mixed.raw',evidence/'mixed.stages']
            if name in ('handoff','first-image','wave-images','image-call','thread-clock','call-bounds'):
                inputs.append(db/'1216-omni/source.json')
            if name in ('image-call','thread-clock','call-bounds'):
                inputs.extend([evidence/'mixed.py',evidence/'live_switch.py',evidence.parent/'code.sha',
                               evidence.parent/'omni_meter.py'])
            if name=='call-bounds':
                inputs.extend([evidence/'affinity14.py',evidence.parent/'A/norm_live.py',evidence.parent/'A/adapter.py'])
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        else:
            signature=cycle.key([name,*(loop.digest(p) for p in files)])
        if signature not in known:
            return dict(name=name,hypothesis=hyp,files=files,trial_key=signature)
    return None

def proceed(args):
    state=cycle.read(cycle.STATE,{})
    if state.get('pending') and args.offline:
        print('OFFLINE_PENDING')
        return
    last=state.get('last')
    cycle.step(args)
    state=cycle.read(cycle.STATE,{})
    if state.get('pending'):
        print('DEVICE_PENDING')
        return
    parent=state.get('last','origin')
    if parent!=last and cycle.read(loop.DB/parent/'record.json',{}).get('kind')=='online':
        print('DEVICE_REVIEW',parent)
        return
    credits=council.refresh()
    job=pending(TRIALS,loop.ROOT,loop.DB,credits['priority'])
    if not job:
        if args.models and not args.no_network:
            council.run(credits)
        print('NEEDS_HYPOTHESIS',state.get('next','请检查已有证据并设计一个新实验。'))
        return
    approval=None
    if job['name'] not in LINKS and job['name'] not in ('pair-table','pair-locality','arrival'):
        raise ValueError('Register the reviewed topic in LINKS before running a new experiment')
    if job['name'] in LINKS:
        approval=cycle.read(council.HOME/'current.json',{})
        if (approval.get('topic')!=LINKS[job['name']] or approval.get('verdict')!='test'
                or cycle.read(council.HOME/approval['id']/'evidence.json',{})!=credits):
            if args.models and not args.no_network:
                council.run(credits)
            print('REVIEW_REQUIRED',job['name'])
            return
        receipt=council.HOME/approval['id']
        loop.check(cycle.read(receipt/'evidence.json')==credits,'stale review')
        loop.check(cycle.read(receipt/'review.json')['answer']['verdict']=='test','proposal not approved')
    folder=cycle.RUN/cycle.uid()
    folder.mkdir(mode=0o700)
    scripts=job.pop('files')
    result=dict(job,parent=parent,kind='codex',auto_promote=False)
    if approval:
        result['council']=approval
        for key in ('proposal','review','evidence'):
            cycle.write(folder/(key+'.json'),cycle.read(receipt/(key+'.json')))
    try:
        if (cycle.RUN/parent/'tests.txt').exists() and last!=parent:
            (folder/'tests.txt').write_bytes((cycle.RUN/parent/'tests.txt').read_bytes())
        else:
            cycle.call(['-m','unittest','discover'],folder/'tests.txt')
        cycle.call([str(scripts[0]),'--out',str(folder)],folder/'run.txt',180)
        data=cycle.read(folder/'result.json')
        for k in ('decision','next'):
            loop.check(isinstance(data[k],str) and data[k].strip(),'missing result field')
        result.update(decision=data['decision'],next=data['next'],limits=data.get('limits','无卡研究'))
        result['feedback']=feedback.measure(folder,result)
        if job['name']=='tilecall':
            row=result['feedback'][0]
            link=f"[图块跨语言调用对照](../archive/{folder.name}/tilecall.md)" if (folder/'tilecall.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='fresh':
            row=result['feedback'][0]
            link=f"[相邻新图对照](../archive/{folder.name}/fresh.md)" if (folder/'fresh.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='defer':
            row=result['feedback'][0]
            link=f"[校验时机对照](../archive/{folder.name}/defer.md)" if (folder/'defer.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='dispatch':
            row=result['feedback'][0]
            link=f"[图片启动前的三个阶段](../archive/{folder.name}/dispatch.md)" if (folder/'dispatch.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='startup':
            row=result['feedback'][0]
            link=f"[图片启动拆分](../archive/{folder.name}/startup.md)" if (folder/'startup.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='position':
            row=result['feedback'][0]
            link=f"[同配置对照](../archive/{folder.name}/position.md)" if (folder/'position.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='ahead':
            row=result['feedback'][0]
            link=f"[预提交对照](../archive/{folder.name}/ahead.md)" if (folder/'ahead.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='natural':
            row=result['feedback'][0]
            link=f"[自然混跑](../archive/{folder.name}/natural.md)" if (folder/'natural.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='processor-guard':
            row=result['feedback'][0]
            link=f"[调用边界](../archive/{folder.name}/processor_guard.md)" if (folder/'processor_guard.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='running-cancel':
            row=result['feedback'][0]
            link=f"[运行中取消](../archive/{folder.name}/running_cancel.md)" if (folder/'running_cancel.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='queued-cancel':
            row=result['feedback'][0]
            link=f"[取消事件](../archive/{folder.name}/queued_cancel.md)" if (folder/'queued_cancel.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='segmented-text':
            row=result['feedback'][0]
            link=f"[分段分类](../archive/{folder.name}/segments.md)" if (folder/'segments.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='text-route':
            row=result['feedback'][0]
            link=f"[分类与反例](../archive/{folder.name}/text_route.md)" if (folder/'text_route.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='split-admission':
            row=result['feedback'][0]
            link=f"[分流事件](../archive/{folder.name}/split_admission.md)" if (folder/'split_admission.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='capacity':
            row=result['feedback'][0]
            link=f"[调度事件](../archive/{folder.name}/capacity.md)" if (folder/'capacity.md').exists() else ''
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。{link}")
        if job['name']=='parallel-parts':
            row=result['feedback'][0]
            result['decision']=(f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。"
                                f"[四线程时延构成](../archive/{folder.name}/parallel_parts.md)")
        if job['name']=='parallel-lut':
            row=result['feedback'][0]
            result['decision']=(f"普通 ARM64，三路对四路查表。{row['reason']}。"
                                f"奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。"
                                f"[四线程配对与反例](../archive/{folder.name}/parallel_lut.md)")
        if job['name']=='entry-binding':
            row=result['feedback'][0]
            label={'supported':'支持','refuted':'否证','unproven':'证据不足'}[row['verdict']]
            result['decision']=(f"四图合成整组错配，原四标记漏检 {row['baseline_misses']}/23，"
                                f"独立入口拒绝 {row['permutation_rejected']}/23。{label}。"
                                f"奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。"
                                f"[入口核对](../archive/{folder.name}/entry_binding.md)")
        if job['name']=='trace-binding':
            row=result['feedback'][0]
            outcome='全部通过' if row['verdict']=='supported' else '出现反例'
            result['decision']=(f"本机四图合成诊断{outcome}，拒绝 {row['rejected']}/{row['negatives']} 组异常证据。"
                                f"奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。"
                                f"[调用归属](../archive/{folder.name}/trace_binding.md)")
        if job['name']=='call-bounds':
            row=result['feedback'][0]
            if row['verdict']=='undetermined':
                label='同线程嵌套边界证据不足'
            else:
                low=row['delta_bounds_ns']['E'][0]/32e6
                label=f'假设同步同线程嵌套，NPU 相对原版调用内差额变化下界为每图 {low:.4f} ms'
            result['decision']=(f"{label}。奖励 {row['reward']}，惩罚 {row['punish']}，证据分 {row['evidence']}。"
                                f"[条件下界](../archive/{folder.name}/call_bounds.md)")
        if job['name']=='thread-clock':
            row=result['feedback'][0]
            label={'supported':'墙钟差额增量超过线程 CPU 增量','refuted':'墙钟差额增量未超过线程 CPU 增量',
                   'no_increase':'预处理时延未增加，前提不成立','undetermined':'证据不足'}[row['verdict']]
            result['decision']=(f"NPU 查表与重排相对原版，{label}。奖励 {row['reward']}，惩罚 {row['punish']}，"
                                f"证据分 {row['evidence']}。[线程计时](../archive/{folder.name}/thread_clock.md)")
        if job['name']=='image-call':
            row=result['feedback'][0]
            label={'supported':'图像调用时长增量超过其余部分','refuted':'图像调用增量占主导的假设被否证',
                   'undetermined':'证据不足'}[row['verdict']]
            result['decision']=(f"NPU 查表与重排相对原版，{label}。奖励 {row['reward']}，惩罚 {row['punish']}。"
                                f"[图像调用分解](../archive/{folder.name}/image_call.md)")
        if job['name']=='wave-images':
            row=result['feedback'][0]
            verdict={'supported':'四图及其余三图平均预处理时长均增加','refuted':'两项均增加的假设被否证',
                     'undetermined':'证据不足'}[row['verdict']]
            result['decision']=(f"NPU 查表与重排相对原版，{verdict}。奖励 {row['reward']}，惩罚 {row['punish']}。"
                                f"[逐轮对照](../archive/{folder.name}/wave_images.md)")
        if job['name']=='first-image':
            row=result['feedback'][0]
            verdict={'supported':'图片处理区间增长占首图等待增量一半以上','refuted':'图片处理区间增长项未超过一半',
                     'no_increase':'首图等待没有增加','undetermined':'证据不足'}[row['verdict']]
            result['decision']=f"{verdict}。奖励 0，惩罚 0。[时间分解](../archive/{folder.name}/first_image.md)"
        if job['name']=='handoff':
            row=result['feedback'][0]
            verdict={'refuted':'否证','supported':'支持','undetermined':'无法判定'}[row['verdict']]
            result['decision']=(f"复用线程晚结束的间隔占首图结束后等待的比例三组均过半，{verdict}。奖励 0，惩罚 0。"
                                f"[等待分解](../archive/{folder.name}/handoff.md)")
        if job['name']=='fifo-order':
            row=result['feedback'][0]
            a,b=(row['groups'][k]['p95_ns']/1e6 for k in ('alternating','clustered'))
            result['decision']=f'模拟单队列等待 P95，交替 {a:g} ms，聚集 {b:g} ms。仅计诊断证据，奖励 0，惩罚 0。'
        if job['name']=='short-str-3-vs-4':
            row=result['feedback'][0]
            verdict='支持' if row['hypothesis_supported'] else '不支持'
            result['decision']=(f"短输入同用 STR，{verdict}三路在五种长度都稳定提速。"
                                f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}。")
        if job['name']=='entry64-vs-32':
            row=result['feedback'][0]
            verdict='支持' if row['hypothesis_supported'] else '不支持'
            result['decision']=(f"四路 STP 代码入口对齐，{verdict}全负载时延缩短。"
                                f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}。")
        if job['name']=='stp-vs-str':
            row=result['feedback'][0]
            verdict='支持' if row['hypothesis_supported'] else '不支持'
            result['decision']=(f"四路查表，STP 相对 STR，{verdict}全部负载时延缩短。"
                                f"{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}。")
        if job['name']=='3-vs-4':
            row=result['feedback'][0]
            verdict='支持' if row['hypothesis_supported'] else '不支持'
            result['decision']=(f"三路相对四路，{verdict}全负载提速。{row['reason']}。"
                                f"奖励 {row['reward']}，惩罚 {row['punish']}。")
        if job['name']=='8-vs-4':
            row=result['feedback'][0]
            result['decision']=f"八路相对四路，{row['reason']}。奖励 {row['reward']}，惩罚 {row['punish']}。"
        if job['name']=='4-vs-2':
            result['decision']=result['feedback'][0]['reason']+'，四路相对两路，详见积分。'
    except Exception as exc:
        result.update(decision='实验未完成，检查运行记录。',next='先修复当前失败，再继续。',error=type(exc).__name__)
        # Keep the failed candidate key until source or evidence changes.
        cycle.remember(folder,result,[*scripts,*folder.glob('*')])
        raise
    cycle.remember(folder,result,[*scripts,*folder.glob('*'),Path(__file__)])
    cycle.finish(state,folder,result)
    print('TRIAL_RECORDED',folder.name)
    if approval and args.models and not args.no_network:
        council.audit(council.refresh())

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--wait',type=int,default=0,choices=range(1001),metavar='SECONDS')
    parser.add_argument('--models',action='store_true')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--no-network',action='store_true')
    args=parser.parse_args()
    args.offline |= args.no_network
    args.force=False
    os.umask(0o077)
    with cycle.locked() as acquired:
        if not acquired or (loop.ROOT/'PAUSE').exists():
            print('PAUSED_OR_BUSY')
            return
        try:
            proceed(args)
        finally:
            council.refresh()
            report.refresh()
if __name__=='__main__':
    main()
