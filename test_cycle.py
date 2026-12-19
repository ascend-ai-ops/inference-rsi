"""Exercise pending-state recovery with synthetic transport only."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import cycle
import loop
import online
import servers
from omni import probe, score
from omni.test_score import wave

PROFILE=dict(arch='aarch64',target='tester@example.invalid',port=22,
             root='/tmp/temporary',cpus='0-3',client='4-7',card='single',auth='ask',template='auto')
IDLE="""| 2     910B2               | OK            | 0 |
| 0                         | 0000:C2:00.0  | 0                  0    / 0                3436 / 65536            |
| No running processes found in NPU 2 |"""

class CheckCycle(unittest.TestCase):
    def test_card(self):
        self.assertEqual(probe.idle_card(IDLE,'single')['state'],'ready')
        for sample,allow in [(IDLE,'1'),(IDLE*2+'\n'+IDLE,'single'),(IDLE.replace('3436','52000'),'2'),
                             (IDLE.replace('OK','ERROR'),'2'),(IDLE.split('No running')[0],'2')]:
            self.assertNotEqual(probe.idle_card(sample,allow)['state'],'ready')

    def test_login(self):
        with patch.object(servers,'active',return_value=False),patch.object(servers.subprocess,'run') as sub:
            self.assertEqual(servers.probe('kp',PROFILE)['state'],'await_login')
            sub.assert_not_called()

    def test_setup(self):
        servers.validate('kp',PROFILE)
        for mod in [dict(password='bad'),dict(cpus='6-8'),dict(root='/x/../y'),
                    dict(template=';touch'),dict(target='-oProxyCommand=x')]:
            with self.assertRaises(ValueError):
                servers.validate('kp',{**PROFILE,**mod})

    def test_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'LOCK',Path(tmp)/'lock'):
            with cycle.locked() as first,cycle.locked() as second:
                self.assertTrue(first)
                self.assertFalse(second)

    @staticmethod
    def transport():
        cfg=dict(rounds=8,size=[1152,768],images='assets',warmups_per_mode=1,
                 delay_ms=90,version=score.VERSION)
        waves=[wave(n,m) for n in range(-1,8) for m in score.order(n)]
        manifest=online.bundle()[1]
        contents={'exit.code':'0','verification.txt':json.dumps(dict(status='ok',pinned=True,device='npu:0',
                  tiles=90,images=15,sha256=manifest['affinity14.py'])),
                  'mixed.raw':'\n'.join(map(json.dumps,waves)),'bench.json':json.dumps(cfg),
                  'score.json':json.dumps(score.evaluate(cfg,waves))}
        data=io.BytesIO()
        with tarfile.open(fileobj=data,mode='w:gz') as t:
            for k,v in contents.items():
                info=tarfile.TarInfo(k)
                buf=v.encode()
                info.size=len(buf)
                t.addfile(info,io.BytesIO(buf))
        return data.getvalue()

    def test_reconnect(self):
        with tempfile.TemporaryDirectory() as tmp,contextlib.ExitStack() as stack:
            r=Path(tmp)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(patch.multiple(cycle,RUN=r,STATE=r/'state.json',preflight=lambda _: None))
            stack.enter_context(patch.object(loop,'DB',r/'archive'))
            stack.enter_context(patch.object(servers,'profiles',return_value={'kp':PROFILE}))
            stack.enter_context(patch.object(servers,'probe',return_value=dict(state='ready',template='full14')))
            ssh=stack.enter_context(patch.object(online,'remote',side_effect=[
                b'',b'running',ConnectionError('lost'),b'done',self.transport()]))
            args=argparse.Namespace(offline=False,no_network=False,wait=0,force=False)
            cycle.step(args)
            job=cycle.read(cycle.STATE)['pending']
            cycle.step(args)
            self.assertEqual(cycle.read(cycle.STATE)['pending'],job)
            cycle.step(args)
            state=cycle.read(cycle.STATE)
            self.assertNotIn('pending',state)
            self.assertEqual(len(state['done']),1)
            self.assertEqual(ssh.call_count,5)
            record=cycle.read(loop.DB/job['id']/'record.json')
            self.assertFalse(record['auto_promote'])
            self.assertEqual(record['decision'],'review')

    def test_actual_jitter_rejected(self):
        w=wave(0,score.BASE)
        w['rows'][3]['target']-=11_000_000
        with self.assertRaisesRegex(ValueError,'jitter'):
            score.validate_wave(w)

    def test_cross_device_mismatch(self):
        from comparison import paired
        a={'device':'910B2','valid_output':True}
        b={'device':'910B2C','valid_output':True}
        self.assertIn('芯片型号未对齐',paired(a,b)['reasons'])

    def test_quota_and_route(self):
        from cloud import budget
        from omni.confirm import select
        row=dict(sku='actions_linux',unitType='minutes',grossAmount=2.38,netAmount=0)
        self.assertEqual(budget([row]),2.38)
        for bad in [dict(grossAmount=9),dict(netAmount=1),dict(sku='unknown')]:
            with self.assertRaises(ValueError):
                budget([{**row,**bad}])
        self.assertEqual(select('aarch64'),'unroll4')
        self.assertEqual(select('x86_64'),'baseline')
