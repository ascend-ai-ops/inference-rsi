"""Independent replay by image completion event. No absolute timestamps leave the check."""
import json
from collections import defaultdict


def check(ok):
    if not ok:
        raise ValueError('invalid handoff evidence')


def recompute(waves,stamps):
    # Bind by the completion worker, independently of the candidate's start map.
    grouped=defaultdict(list)
    for wave in waves:
        grouped[wave['n']].append(wave['rows'])
    check(set(grouped)==set(range(8)))
    result=[]
    for n in range(8):
        (rows,)=grouped[n]
        check(len(rows)==6 and len(set(r['rid'] for r in rows))==6)
        def get(row,name):
            (entry,)=stamps[row['rid']][name]
            check(row['start']<=entry[0]<=row['end'])
            return entry
        d=get(rows[1],'stage_dispatch')[0]
        s,pid,tid=get(rows[1],'preprocess_start')
        completions=[]
        for row in rows[2:]:
            a=get(row,'preprocess_start')
            z=get(row,'preprocess_end')
            check(a[1:]==z[1:] and a[0]<=d<=z[0])
            completions.append(z)
        check(len(set(z[1:] for z in completions))==4)
        (r,)=[t for t,p,w in completions if (p,w)==(pid,tid)]
        f=sorted(z[0] for z in completions)[0]
        check(d<=f<=r<=s)
        wait,first,residual=s-d,f-d,s-r
        q=wait-first
        result.append(dict(wait_ns=wait,first_ns=first,q_ns=q,h_ns=q-residual,residual_ns=residual))
    totals={k:sum(row[k] for row in result) for k in result[0]}
    q,h=totals['q_ns'],totals['h_ns']
    return dict(totals,rounds=result,share_pct=100*h/q if q else None,
                earliest=sum(row['q_ns']==row['residual_ns'] for row in result))


def verify(raw,stages,doc):
    stamps=defaultdict(lambda:defaultdict(list))
    for line in stages.splitlines():
        p=line.split()
        if len(p)==7 and p[5]=='preprocessing':
            stamps[p[4]][p[6]].append(tuple(int(p[i]) for i in (0,2,3)))
    records=[w for w in map(json.loads,raw.splitlines()) if w['n']>=0]
    check(set(doc['groups'])==set('NAE'))
    summaries={}
    passes=[]
    for k in 'NAE':
        try:
            actual=recompute([w for w in records if w['tag']==k],stamps)
        except (ValueError,TypeError,KeyError,IndexError):
            actual=None
        check(actual==doc['groups'][k])
        if not actual or actual['q_ns']==0:
            summaries[k]=dict(valid=False)
            continue
        rounds=actual.pop('rounds')
        summaries[k]=dict(actual,valid=True,n=8,
                          q_by_round_ns=[r['q_ns'] for r in rounds],
                          h_by_round_ns=[r['h_ns'] for r in rounds])
        passes.append(2*actual['h_ns']>actual['q_ns'])
    verdict='refuted' if False in passes else 'supported' if len(passes)==3 else 'undetermined'
    check(verdict==doc['verdict'])
    return summaries,verdict
