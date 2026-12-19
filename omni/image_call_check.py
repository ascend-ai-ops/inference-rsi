"""Replay host-call containment by independent subset counting and integer sums."""
import json
from .handoff_check import check
from .wave_images_check import extract


def replay(raw,stages):
    durations=extract(raw,stages)
    stamps={}
    for line in stages.splitlines():
        fields=line.split()
        check(len(fields)==7)
        t,_,_,_,rid,stage,name=fields
        if stage=='preprocessing' and name in ('preprocess_start','preprocess_end'):
            check((rid,name) not in stamps)
            stamps[rid,name]=int(t)
    batches={}
    ids=set()
    previous=-1
    for w in map(json.loads,raw.splitlines()):
        k,n=w['tag'],w['n']
        rows=w['rows']
        check((k,n) not in batches and len(rows)==(2 if k=='T' else 6))
        spans=[]
        for i,r in enumerate(rows):
            key=r['rid']
            a=stamps[key,'preprocess_start']
            b=stamps[key,'preprocess_end']
            check(key not in ids and previous<r['start']<=a<b<=r['end'])
            check(r['kind']==('text' if i<2 else 'jpeg'))
            spans.append((a,b))
            ids.add(key)
        previous=max(r['end'] for r in rows)
        check(len(w['events'])==len(rows)-2)
        batches[k,n]=(w['events'],spans)
    check(len(batches)==36 and len(ids)==180 and len(stamps)==360)
    check(all((k,n) in batches for k in 'TNAE' for n in range(-1,8)))
    results={}
    for k in 'NAE':
        mode,device=('device_lut','npu:0') if k=='E' else (k,'cpu')
        rows=[]
        for n in range(8):
            calls,windows=batches[k,n]
            seen=set()
            paths={0:1}
            for event in calls:
                a,b=event['start'],event['end']
                check(type(a)==type(b)==int and a<b and (a,b) not in seen)
                check(all(y>a and b>x for x,y in seen))
                seen.add((a,b))
                check(event['mode']==mode and event['device']==device and event['tiles']==7)
                slots=[i for i,(s,t) in enumerate(windows) if s<=a and b<=t]
                check(slots and min(slots)>=2)
                nxt={}
                for mask,count in paths.items():
                    for j in slots:
                        bit=1<<(j-2)
                        if not bit&mask:
                            nxt[mask|bit]=nxt.get(mask|bit,0)+count
                paths=nxt
            check(paths.get(15,0)>0)
            p=sum(b-a for a,b in windows[2:])
            check(p==sum(durations[k]['rounds'][n]['durations_ns']))
            c=sum(y-x for x,y in seen)
            rows.append(dict(n=n,p=p,c=c,r=p-c,matches=paths[15]))
        results[k]=rows
    return results


def verify(raw,stages,doc):
    try:
        rows=replay(raw,stages)
    except (ValueError,TypeError,KeyError,IndexError):
        check(doc['verdict']=='undetermined')
        return None
    check(rows==doc['rounds'])
    sums={k:[sum(row[t] for row in group) for t in 'pcr'] for k,group in rows.items()}
    check(sums==doc['totals'])
    delta={k:[sum(8*x[t]-sums['N'][i] for x in group)//8 for i,t in enumerate('pcr')]
           for k,group in rows.items()}
    check(delta==doc['change'])
    dp,dc,dr=delta['E']
    check(dp==dc+dr)
    verdict='refuted' if dp<=0 or 2*dc<=dp else 'supported'
    check(doc['verdict']==verdict)
    bad=[]
    for r in rows['E']:
        p=8*r['p']-sums['N'][0]
        c=8*r['c']-sums['N'][1]
        if p<=0 or 2*c<=p:
            bad.append(r['n']+1)
    return dict(verdict=verdict,totals_ns=sums,change_ns=delta,counterexamples=bad,
                by_round={k:[[row[t] for t in ('p','c','r','matches')] for row in group]
                          for k,group in rows.items()})
