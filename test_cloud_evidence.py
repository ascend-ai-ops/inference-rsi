"""In-memory fixtures for the two CPU artifacts. No GitHub access."""
import io
import json
import unittest
import zipfile

from cloud_evidence import MAX_MEMBER, validate


HEAD = 'e' * 40
EXPECTED = dict(schema='ops-smoke-v1', source='synthetic', checks={'no_capacity': 'hold'},
                receipt_sha256='a'*64, completion_sha256='b'*64, auto_promote=False)
X86, ARM = 'omni-ubuntu-24.04', 'omni-ubuntu-24.04-arm'
LOG = '...ss\n-----\nRan 5 tests in 0.42s\n\nOK (skipped=2)\nREVIEW private-example\n'


def artifact(arch='x86_64', commit=HEAD, ops=EXPECTED, root='', tests=LOG, extra=None, raw=None):
    report = dict(arch=arch, commit=commit, ops=ops, cpu='private-example')
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(root + 'cloud.json', raw if raw is not None else json.dumps(report))
        if tests is not None:
            archive.writestr(root + 'r20261219-000000-abcdef/tests.txt', tests)
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    return data.getvalue()


class CloudEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.archives = {X86: artifact(), ARM: artifact('aarch64', root='runs/',
                         tests='.\r\n-----\r\nRan 1 test in 0.01s\r\n\r\nOK\r\n')}

    def reject(self, data):
        with self.assertRaises(ValueError) as ex:
            validate({**self.archives, X86: data}, HEAD, EXPECTED)
        self.assertNotIn('private-example', str(ex.exception))

    def test_both_architectures(self):
        report = validate(self.archives, HEAD, EXPECTED)
        self.assertEqual(set(report), {'x86_64', 'aarch64'})
        self.assertEqual(report['x86_64'], dict(artifact=X86, arch='x86_64', commit=HEAD,
                                               tests=5, skipped=2, ops=EXPECTED))
        self.assertEqual(report['aarch64']['tests'], 1)
        self.assertEqual(report['aarch64']['skipped'], 0)
        self.assertNotIn('private-example', json.dumps(report))

    def test_matrix_and_head(self):
        for archives in ({X86: artifact()}, {**self.archives, 'other': artifact()},
                         {**self.archives, ARM: artifact()}):
            with self.assertRaises(ValueError):
                validate(archives, HEAD, EXPECTED)
        with self.assertRaises(ValueError):
            validate(self.archives, HEAD[:7], EXPECTED)
        self.reject(artifact(commit='f'*40))
        self.reject(artifact(arch='aarch64'))

    def test_full_smoke_identity(self):
        for ops in (None, dict(EXPECTED, auto_promote=0), dict(EXPECTED, receipt_sha256='c'*64),
                    dict(EXPECTED, checks={}), dict(EXPECTED, unexpected=True)):
            self.reject(artifact(ops=ops))

    def test_test_summary(self):
        for log in (None, '', 'OK\n', LOG.replace('5 tests', '0 tests'),
                    LOG.replace('skipped=2', 'skipped=5'), LOG.replace('OK', 'FAILED'),
                    LOG.replace('OK (skipped=2)', 'OK (unexpected successes=1)'),
                    LOG + LOG, LOG + 'FAILED (errors=1)\n', b'\xff'):
            self.reject(artifact(tests=log))

    def test_ambiguous_layout(self):
        self.reject(artifact(extra={'runs/cloud.json': '{}'}))
        self.reject(artifact(extra={'old/tests.txt': LOG}))
        self.reject(artifact(root='../'))
        self.reject(artifact(tests=None, extra={'runs/r1/tests.txt': LOG}))
        self.reject(artifact(tests=None, extra={'../tests.txt': LOG}))

    def test_invalid_or_oversized_members(self):
        self.reject(b'private-example')
        self.reject(artifact(raw='{"private-example":'))
        raw = '{"arch":"other","arch":"x86_64","commit":"%s","ops":%s}' % (HEAD, json.dumps(EXPECTED))
        self.reject(artifact(raw=raw))
        self.reject(artifact(tests=LOG + ' ' * MAX_MEMBER))
        self.reject(artifact(raw=json.dumps(dict(arch='x86_64', commit=HEAD, ops=EXPECTED))
                                 + ' ' * MAX_MEMBER))


class RunVerificationTest(unittest.TestCase):
    def setUp(self):
        import cloud
        from ops.scenarios import smoke
        self.verify = cloud.evidence
        self.run = dict(head_sha=HEAD, id=42, status='completed', conclusion='success',
                        event='workflow_dispatch', head_branch='codex/service-ops-ci',
                        html_url='https://github.com/example/inference-rsi/actions/runs/42')
        self.jobs = [dict(head_sha=HEAD, name='verify ('+n[5:]+')',
                          html_url=self.run['html_url']+'/job/'+str(i), conclusion='success')
                     for i,n in enumerate((X86, ARM))]
        self.items = [dict(name=n, id=i, expired=False, size_in_bytes=1000)
                      for i,n in enumerate((X86, ARM))]
        self.data = [artifact(arch, ops=smoke()) for arch in ('x86_64','aarch64')]

    def validate_run(self):
        path = 'repo/actions/runs/42'
        api = {path+'/jobs':dict(jobs=self.jobs), path+'/artifacts':dict(artifacts=self.items)}
        return self.verify('repo', self.run, HEAD, api.__getitem__,
                           lambda url: self.data[int(url.split('/')[-2])])

    def test_dispatch_and_job_identity(self):
        self.assertEqual(self.validate_run()['commit'], HEAD)
        self.run['event'] = 'pull_request'
        with self.assertRaises(ValueError):
            self.validate_run()
        self.run['event'] = 'workflow_dispatch'
        self.jobs[0]['head_sha'] = 'f'*40
        with self.assertRaises(ValueError):
            self.validate_run()

    def test_expired_tampered_and_duplicate(self):
        self.items[0]['expired'] = True
        with self.assertRaises(ValueError):
            self.validate_run()
        self.items[0]['expired'] = False
        self.items[0]['digest'] = 'sha256:'+'0'*64
        with self.assertRaises(ValueError):
            self.validate_run()
        self.items.append(self.items[0])
        with self.assertRaisesRegex(ValueError, 'Incomplete artifacts'):
            self.validate_run()
