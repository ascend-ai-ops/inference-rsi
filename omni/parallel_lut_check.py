"""Replay four-worker timing records. Do not score any partially overlapping run."""
from statistics import median
import re


SOURCE='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75'
PIXELS={'224':[224**2],'448':[448**2],'7tiles':[546*364]+[448**2]*6,
        '672':[672**2],'wide':[1600*400]}
KERNELS={'a':'unroll4','b':'unroll3'}


def require(condition):
    if not condition:
        raise ValueError('invalid parallel LUT evidence')


def tile(record,size):
    require(type(record['n']) is int and record['n']==size)
    require(record['verified']==['baseline','unroll3'])
    for key in ('input_sha256','expected_sha256'):
        require(re.fullmatch('[0-9a-f]{64}',record[key]))
    return record['input_sha256']


class Timeline:
    """A worker can reach the next gate before another finishes the previous image."""
    def __init__(self):
        self.tids=None
        self.ends=[0]*4

    def read(self,measurement,kernel,repeats,quality=None):
        require(measurement['kernel']==kernel)
        ids=measurement['tids']
        require(len(ids)==len(set(ids))==4 and all(type(x) is int and x>0 for x in ids))
        if self.tids is None:
            self.tids=tuple(ids)
        require(tuple(ids)==self.tids)
        valid=measurement['ok']
        require(len(valid)==4 and all(type(x) is bool for x in valid))
        spans=measurement['spans']
        require(len(spans)==repeats)
        elapsed=0
        for span in spans:
            release=span['release']
            require(type(release) is int and release>=0 and len(span['workers'])==4)
            starts=[]
            for i,(ready,start,end) in enumerate(span['workers']):
                require(all(type(t) is int for t in (ready,start,end)))
                require(self.ends[i]<=ready<=release<=start<=end)
                self.ends[i]=end
                starts.append(start)
            elapsed+=max(self.ends)-release
            if quality is not None:
                quality['skew'].append(max(starts)-release)
                quality['overlap'].append(min(self.ends)-max(starts))
        return elapsed/repeats,all(valid)


def summary(values):
    center=median(values)
    spread=median(abs(v-center) for v in values)
    wins=sum(v>0 for v in values)
    return center,spread,wins


def replay(doc):
    require(doc['arch'] in ('arm64','aarch64') and doc['affinity']=='default')
    require(type(doc['threads']) is int and doc['threads']==4 and doc['os'])
    require((doc['baseline'],doc['candidate'])==('unroll4','unroll3'))
    require(doc['source_sha256']==SOURCE)
    tails=doc['tails']
    sizes=[*range(13),255,256,257,258]
    require(len(tails)==len(sizes))
    for item,n in zip(tails,sizes):
        tile(item,n)
    blocks=doc['blocks']
    require([b['seed'] for b in blocks]==list(range(34021,34026)))
    timeline=Timeline()
    data={s:dict(empty=[],skew=[],overlap=[],a=[],b=[],errors=[]) for s in PIXELS}
    for number,block in enumerate(blocks,1):
        require(set(block['raw'])==set(PIXELS))
        for shape,group in block['raw'].items():
            dims=[3*p for p in PIXELS[shape]]
            total=sum(dims)
            repeats=(2_000_000+total-1)//total
            require(type(group['repeats']) is int and group['repeats']==repeats)
            workers=group['workers']
            require(len(workers)==4 and all(len(row)==len(dims) for row in workers))
            hashes={tuple(tile(t,n) for t,n in zip(row,dims)) for row in workers}
            require(len(hashes)==4)
            q=data[shape]
            duration,ok=timeline.read(group['empty'],'empty',repeats)
            q['empty'].append(duration)
            if not ok:
                q['errors'].append([number,0,'empty'])
            require(set(group['warmup'])==set(KERNELS))
            for tag,kernel in KERNELS.items():
                _,ok=timeline.read(group['warmup'][tag],kernel,repeats)
                if not ok:
                    q['errors'].append([number,0,tag])
            pairs=group['pairs']
            require([p['order'] for p in pairs]==['AB','BA']*5)
            for position,pair in enumerate(pairs,1):
                for tag in pair['order'].lower():
                    duration,ok=timeline.read(pair[tag],KERNELS[tag],repeats,q)
                    q[tag].append(duration)
                    if not ok:
                        q['errors'].append([number,position,tag])
    return data


def verify(doc):
    try:
        data=replay(doc)
    except (TypeError,IndexError,KeyError,AttributeError,OverflowError) as exc:
        raise ValueError('incomplete parallel LUT evidence') from exc
    fields=('gain_pct','mad_pct','wins','median_a_ns','median_b_ns','block_stats',
            'overlap_failures','min_overlap_ns','median_overlap_ns','measured_batches',
            'sync_ns','release_to_last_start_ns','nonpositive_pairs','output_errors')
    result={name:{} for name in fields}
    good=True
    bad=False
    for shape,q in data.items():
        for key in ('a','b'):
            result['median_'+key+'_ns'][shape]=round(median(q[key]),2)
        result['sync_ns'][shape]=round(median(q['empty']),2)
        result['release_to_last_start_ns'][shape]=median(q['skew'])
        result['measured_batches'][shape]=len(q['overlap'])
        result['overlap_failures'][shape]=sum(t<=0 for t in q['overlap'])
        result['min_overlap_ns'][shape]=max(0,min(q['overlap']))
        result['median_overlap_ns'][shape]=median(max(0,t) for t in q['overlap'])
        result['output_errors'][shape]=q['errors']
        gains=[100*(1-b/a) if a and b else None for a,b in zip(q['a'],q['b'])]
        result['nonpositive_pairs'][shape]=[i for i,v in enumerate(gains,1) if v is not None and v<=0]
        stats=[]
        for i in range(0,50,10):
            part=gains[i:i+10]
            if None in part:
                stats.append(None)
                continue
            m,s,w=summary(part)
            stats.append(dict(gain_pct=round(m,3),mad_pct=round(s,3),wins=w))
        result['block_stats'][shape]=stats
        if None in gains:
            for key in ('gain_pct','mad_pct','wins'):
                result[key][shape]=None
            good=False
            continue
        m,s,w=summary(gains)
        result['gain_pct'][shape]=round(m,3)
        result['mad_pct'][shape]=round(s,3)
        result['wins'][shape]=w
        good &= w>=40 and m>3*s
        bad |= w<=10 and m< -3*s
    verified=not any(result['output_errors'].values())
    complete=not any(result['overlap_failures'].values())
    verdict='undetermined' if not complete else 'supported' if verified and good else 'refuted'
    utility=(2 if good else -3 if bad else 0) if verified and complete else 0
    return dict(result,utility=utility,verdict=verdict,output_verified=verified,
                pairs_per_load=50,blocks=5,threads=4,tail_checks=17,
                reference='unroll4',candidate='unroll3',stable_regression=verified and complete and bad)
