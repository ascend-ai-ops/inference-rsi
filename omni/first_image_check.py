"""Check the first-image decomposition independently using end-time order and signed differences."""
from collections import defaultdict
import json

from .handoff_check import recompute, check


def extract(raw,stages):
    stamps=defaultdict(lambda:defaultdict(list))
    for line in stages.splitlines():
        fields=line.split()
        if len(fields)==7 and fields[5]=='preprocessing':
            stamps[fields[4]][fields[6]].append(tuple(int(fields[j]) for j in (0,2,3)))
    waves=[w for w in map(json.loads,raw.splitlines()) if w['n']>=0]
    grouped={}
    for tag in 'NAE':
        records=sorted((w for w in waves if w['tag']==tag),key=lambda w:w['n'])
        handoff=recompute(records,stamps)
        rounds=[]
        for w,r in zip(records,handoff['rounds']):
            _,text,*images=w['rows']
            dispatch=stamps[text['rid']]['stage_dispatch'][0][0]
            times=sorted((stamps[row['rid']]['preprocess_end'][0][0],
                          stamps[row['rid']]['preprocess_start'][0][0]) for row in images)
            finish,start=times[0]
            winners=[b for f,b in times if f==finish]
            check(all(b==start for b in winners))
            duration=finish-start
            elapsed=dispatch-start
            check(duration>=elapsed>=0 and duration-elapsed==r['first_ns'])
            rounds.append(dict(duration_ns=duration,elapsed_ns=elapsed,wait_ns=r['first_ns'],
                               winners=len(winners)))
        sums={key:sum(r[key] for r in rounds) for key in ('duration_ns','elapsed_ns','wait_ns')}
        grouped[tag]=dict(sums,rounds=rounds)
    return grouped


def verify(raw,stages,doc):
    try:
        groups=extract(raw,stages)
    except (KeyError,ValueError,IndexError,TypeError):
        check(doc['verdict']=='undetermined')
        return None
    check(groups==doc['groups'])
    deltas={}
    for tag in 'AE':
        # Sum signed differences instead of subtracting precomputed totals.
        pairs=list(zip(groups[tag]['rounds'],groups['N']['rounds']))
        t=sum(x['wait_ns']-y['wait_ns'] for x,y in pairs)
        p=sum(x['duration_ns']-y['duration_ns'] for x,y in pairs)
        s=sum(y['elapsed_ns']-x['elapsed_ns'] for x,y in pairs)
        check(len(pairs)==8 and p+s==t)
        deltas[tag]=dict(t_ns=t,p_ns=p,s_ns=s,share_pct=100*p/t if t>0 else None)
    check(deltas==doc['deltas'])
    e=deltas['E']
    verdict='no_increase' if e['t_ns']<=0 else 'refuted' if e['p_ns']<=e['s_ns'] else 'supported'
    check(verdict==doc['verdict'])
    summaries={}
    for tag,g in groups.items():
        rows=g.pop('rounds')
        summaries[tag]=dict(g,n=len(rows),ties=sum(r['winners']>1 for r in rows),
                            per_round_ns=[[r['duration_ns'],r['elapsed_ns'],r['wait_ns']] for r in rows])
    return dict(groups=summaries,deltas=deltas,verdict=verdict)
