"""Independent inputs, immutable reference results and per-case template observations."""
import asyncio
from hashlib import sha256
import json
from types import FunctionType

from . import text_route as base
from . import route_evidence, segments_holdout

BASE='r20261219-220841-4ebb91'
FAILURE='r20261219-215955-187cc1'
REVIEW='fea5672b87abab1608877786d4b827019c3d3c5d5783dbb1239c8fe845737964'
PINS={
    'omni/segments_check.py':'2a2bc285b8b8522bc2c9f0ba185ddf59070fa32730571f8bf16be8c38ba72592',
    'omni/segments_holdout.py':'1be7b50599005bb81c5c8b441aada173448d1beee70c9b31428b3e6a752305c9',
    'omni/text_route.py':'66e8ec473627907c834ec5166d9a13bd94bf324becbcbe10b53bfef40452fe24',
    'omni/text_route_check.py':'552e7027400a0c12281e632c47d8a18b73ef561a4904918df5454f2a76ea7cc6',
    'omni/route_evidence.py':'198bbdf280d4e27dc658551f64aaf43e46c916f666ca61d9209e7a158433030b',
    f'archive/{BASE}/result.json':'ef677b281b4b717c3322907931a8f13a9e2c8658539b02004e5638ecf4ca9666',
    f'archive/{FAILURE}/result.json':'ce811640de7c6312ebfeb313a5bb26ff983dfb7f7f3aeb1d95df8315c12b2b2b',
}
RULE=('原回归47例中8个明确纯文本必须全部放行。留出严格纯文本列表必须全部放行。'
      '任一媒体、歧义、无效或其他保守排除样本进入文本队列即否证。'
      '缺指纹、分支、实际入口、模板实参或独立复核即待核实。')


def require(ok):
    if not ok:
        raise ValueError('inconsistent segment reference')


def public_shape(value,key=''):
    # Bound field names and values even though only synthetic data are accepted.
    if type(value) is dict:
        return {k if k in route_evidence.FIELDS else 'extra'+str(i):public_shape(v,k)
                for i,(k,v) in enumerate(value.items())}
    if type(value) is list:
        return [public_shape(v,key) for v in value]
    if type(value) is float:
        return 'float'
    return route_evidence.shape(value,key)


def encoded(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def regression_class(row):
    kind=row['reference']
    if row['ambiguous']:
        return 'ambiguous'
    if kind=='text':
        return 'strict'
    if kind=='invalid':
        return 'invalid'
    if kind in ('tts','tokens'):
        return 'other'
    return 'media'


async def observe(root,corpus,classifier=None):
    """Retain the previous replay bytecode. Instrument its real dispatch and template."""
    records=[]
    def reference(directory):
        ns,lines=base.reference(directory)
        original,render=ns['execute'],ns['render_chat_template']
        async def execute(stage,payload):
            enqueue=stage.scheduler.enqueue
            def receive(message):
                req=message.data.request
                visible=(req.inputs,req.params,req.metadata)
                before=repr(visible)
                entry=dict(shape=[public_shape(x) for x in visible],template='not_called',
                           input_digest=sha256(before.encode()).hexdigest())
                if classifier is not None:
                    decision=classifier(req)
                    require(type(decision) is bool and repr((req.inputs,req.params,req.metadata))==before)
                    entry['after']='text' if decision else 'ordinary'
                records.append(entry)
                enqueue(message)
            stage.scheduler.enqueue=receive
            return await original(stage,payload)
        def template(proc,messages,**kwargs):
            require(records[-1]['template']=='not_called')
            records[-1]['template']=public_shape(messages)
            return render(proc,messages,**kwargs)
        ns.update(execute=execute,render_chat_template=template)
        return ns,lines
    scope=dict(vars(base),reference=reference,corpus=corpus)
    replay=FunctionType(base.replay.__code__,scope)
    doc=await replay(root)
    require(len(records)==len(doc['rows'])==len(doc['visible']))
    for obs,row,entry in zip(records,doc['rows'],doc['visible']):
        require(obs['input_digest']==sha256(entry.encode()).hexdigest())
        require(row['reference']!='text' or obs['template']!='not_called')
    return doc,records


def protocol(root,classifier=None):
    for name,pin in PINS.items():
        require(sha256((root/name).read_bytes()).hexdigest()==pin)
    archived=root/'archive'/BASE
    previous=json.loads((archived/'result.json').read_text())
    old=route_evidence.evidence(root,archived)
    ns,lines=base.reference(root)
    hold=list(segments_holdout.samples(ns))
    labels=[v[3] for v in hold]
    require({'strict','invalid','media','ambiguous'}<=set(labels))
    payload=dict(design=REVIEW,criteria=RULE,sources=old['source_sha256'],functions=lines,
                 source_pin=base.PIN,inputs=PINS,groups={})
    used=set()
    for group,generate in [('regression',base.corpus),('holdout',lambda unused:[v[:3] for v in hold])]:
        doc,records=asyncio.run(observe(root,generate,classifier))
        require(doc['functions']==lines)
        if group=='regression':
            require(all(doc[k]==previous[k] for k in doc))
        else:
            require(len(hold)==len(records))
        for i,(row,obs) in enumerate(zip(doc['rows'],records)):
            expected=regression_class(row) if group=='regression' else labels[i]
            require(row['case']==i+1)
            if group=='holdout':
                require(obs['input_digest'] not in used)
            used.add(obs['input_digest'])
            obs.update(case=i+1,reference=row['reference'],expected=expected,before=row['lane'])
        payload['groups'][group]=records
    return payload
