"""Follow-up to the first review. Compare only within each workload."""
from loop import DB, ROOT, check, json, mean, save, Path
p=DB/'1216-omni'
a=json.loads((p/'combo.json').read_text())['1152×768']
raw=ROOT.parent/'tests/omni_gil/size16/E/mixed.raw'
from loop import digest
check(digest(raw)==json.loads((p/'source.json').read_text())['E/mixed.raw'],'source drift')
waves={m:{} for m in 'NAE'}
for w in map(json.loads,raw.read_text().splitlines()):
    m=w['tag']
    if w['n']<0 or m=='T':
        continue
    events=w['events']
    check(len(events)==4 and all(e['tiles']==7 and e['end']>e['start'] for e in events),'event mismatch')
    check(w['n'] not in waves[m],'duplicate')
    waves[m][w['n']]=mean((e['end']-e['start'])/1e6 for e in events)
check(all(set(v)==set(range(8)) for v in waves.values()),'missing wave')
single={m:a[m]['image'] for m in waves}
mixed={m:mean(v.values()) for m,v in waves.items()}
slow=sum(waves['E'][i]>waves['N'][i] for i in range(8))
decision=f"图像函数主机计时，混跑 NPU 比原版慢 {slow}/8 轮。"
next_step=('固定混跑，拆分逐块上传、索引转换、查表和连续化的主机等待及设备时间，再单改上传粒度。' if slow>=6 else '复测轮次和输入变化，暂缓归因。')
result=dict(parent=p.name,hypothesis='混跑时图像处理仍会比原版快',image_only_ms=single,mixed_ms=mixed,rounds=waves,
 decision=decision,next=next_step,limits='两负载分别比较，裁剪和服务启动不同。主机计时含等待，不等于核执行时间。6/8 只用于排查排序。')
print(json.dumps(result,ensure_ascii=False,indent=2))
target=DB/'1219-mixed'
if target.exists():
    check(json.loads((target/'record.json').read_text())==json.loads(json.dumps(result)),'result drift')
else:
    save(target.name,{'mixed.py':Path(__file__),'loop.py':ROOT/'loop.py'},result)
