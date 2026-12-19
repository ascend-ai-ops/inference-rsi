"""Conservative cross-host summary. Device/CPU mismatch must remain visible."""
import json
from loop import digest
from servers import cpu_list

def paired(a,b):
    reasons=[]
    for k,what in [('protocol','场景'),('workload','输入'),('output_hashes','输出'),('bundle','代码'),
                   ('device','芯片型号'),('cores','服务核数'),('processor','处理器实现')]:
        if not a.get(k) or a.get(k)!=b.get(k):
            reasons.append(what+'未对齐')
    if not (a['valid_output'] and b['valid_output']):
        reasons.append('存在输出分歧')
    if reasons:
        return dict(state='unmatched',reasons=reasons)
    # CPU-only contribution: compare against original CPU layout on each system.
    def gains(data):
        base=data['records']['N']
        trial=data['records']['A']
        return [100*(1-y['image_ttft']/x['image_ttft']) for x,y in zip(base,trial)]
    kp,x=gains(a),gains(b)
    if not kp or len(kp)!=len(x) or min(kp)<=0 or min(x)<0 or sum(kp)<=sum(x):
        reasons.append('CPU 查表的跨机首字降幅或逐轮方向未通过')
    for host in [a,b]:
        for k in ('image_tpot','image_e2e','short_ttft','long_tpot'):
            if host['modes']['A'][k]>host['modes']['N'][k]:
                reasons.append(host['arch']+' '+k+' 增加')
    return dict(state='hold' if reasons else 'manual_review',reasons=reasons,
                kp_gain_pct=kp,x86_gain_pct=x,auto_promote=False)

def comparison(runs,completed,folder,p,result):
    def snapshot(d,score):
        card=json.loads((d/'card.json').read_text())
        metadata=(d/'metadata.txt').read_text()
        line=next((l for l in metadata.splitlines() if l.endswith('/processing_minicpmo.py')),'')
        env=json.loads((d/'resources.json').read_text())
        return dict(score,arch=env['arch'],device=card['device'],cores=env['cores'],
                    bundle=digest(d/'bundle.json'),processor=line.split()[0] if line else '')
    if not (folder/'card.json').exists():
        return {'state':'missing_hardware_metadata'}
    (folder/'resources.json').write_text(json.dumps(dict(arch=p['arch'],cores=len(cpu_list(p['cpus'])))))
    this=snapshot(folder,result)
    for job in reversed(list(completed.values())):
        other=runs/job
        if not (other/'resources.json').exists():
            continue
        prev=snapshot(other,json.loads((other/'score.json').read_text()))
        if prev['arch']!=this['arch'] and prev['bundle']==this['bundle']:
            pair=(this,prev) if this['arch']=='aarch64' else (prev,this)
            return dict(paired(*pair),other=job)
    return dict(state='waiting_for_peer')
