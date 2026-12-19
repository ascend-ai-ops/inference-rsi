"""Exercise the GitHub guard with no Git processes, credentials or network."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cloud


BRANCH = 'codex/service-ops-ci'
HEAD = 'a' * 40
OTHER = 'b' * 40
REPO = 'repos/example/inference-rsi'
WORKFLOW = REPO + '/actions/workflows/omni.yml'
BILLING = 'users/example/settings/billing/usage/summary?product=actions'


def run_record(run_id, branch=BRANCH, sha=HEAD, status='completed'):
    return dict(id=run_id, head_branch=branch, head_sha=sha, status=status,
                html_url=f'https://github.com/example/inference-rsi/actions/runs/{run_id}')


class CloudGuardTest(unittest.TestCase):
    def setUp(self):
        self.primary = Path.cwd().resolve() / 'primary'
        self.paused = set()
        self.git = {
            ('rev-parse', '--git-common-dir'): str(self.primary / '.git'),
            ('remote', 'get-url', 'origin'): 'https://github.com/example/inference-rsi.git',
            ('rev-parse', 'HEAD'): HEAD,
            ('branch', '--show-current'): BRANCH,
            ('status', '--porcelain'): '',
        }
        self.responses = {
            'user': dict(login='example', plan=dict(name='free')),
            REPO: dict(private=True),
            BILLING: dict(usageItems=[]),
            REPO + '/git/ref/heads/' + BRANCH: dict(object=dict(sha=HEAD)),
            WORKFLOW + '/runs?per_page=30': dict(workflow_runs=[]),
        }
        self.posts = []

    def api(self, request, timeout):
        base = 'https://api.github.com/'
        self.assertTrue(request.full_url.startswith(base))
        path = request.full_url[len(base):]
        if request.get_method() == 'POST':
            self.posts.append((path, json.loads(request.data)))
            response = io.BytesIO()
            response.status = 204
        else:
            self.assertEqual(request.get_method(), 'GET')
            response = io.BytesIO(json.dumps(self.responses[path]).encode())
            response.status = 200
        return response

    def invoke(self, action='--dispatch'):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['cloud.py', action, '--branch', BRANCH]), \
                patch.object(cloud.Path, 'exists', autospec=True, side_effect=self.paused.__contains__), \
                patch.object(cloud, 'git', side_effect=lambda *args: self.git[args]), \
                patch.object(cloud.subprocess, 'check_output', return_value=b'password=mock\n') as credential, \
                patch.object(cloud.urllib.request, 'urlopen', side_effect=self.api) as http, \
                redirect_stdout(output):
            cloud.main()
            if self.paused and action == '--dispatch':
                credential.assert_not_called()
                http.assert_not_called()
        return output.getvalue()

    def test_dispatch_only_selected_ref(self):
        self.responses[WORKFLOW + '/runs?per_page=30']['workflow_runs'] = [run_record(1, sha=OTHER)]
        self.assertIn('Submitted ' + HEAD, self.invoke())
        self.assertEqual(self.posts, [(WORKFLOW + '/dispatches', dict(ref=BRANCH))])

    def test_pause_in_worktree_or_primary(self):
        for path in (Path('PAUSE'), self.primary / 'PAUSE'):
            with self.subTest(path=path):
                self.paused = {path}
                self.assertIn('PAUSED', self.invoke())
        self.assertFalse(self.posts)

    def test_local_branch_dirty_tree_and_remote_drift(self):
        for command, value in [(('branch', '--show-current'), 'main'),
                               (('status', '--porcelain'), ' M cloud.py')]:
            with self.subTest(command=command), patch.dict(self.git, {command: value}):
                with self.assertRaisesRegex(ValueError, 'clean matching'):
                    self.invoke()
        self.responses[REPO + '/git/ref/heads/' + BRANCH]['object']['sha'] = OTHER
        with self.assertRaisesRegex(ValueError, 'clean matching'):
            self.invoke()
        self.assertFalse(self.posts)

    def test_duplicate_or_busy(self):
        for run in (run_record(1), run_record(2, 'main', OTHER, 'queued'),
                    run_record(3, sha=OTHER, status='in_progress')):
            with self.subTest(run=run):
                self.responses[WORKFLOW + '/runs?per_page=30']['workflow_runs'] = [run]
                self.assertIn('already submitted or in progress', self.invoke())
        self.assertFalse(self.posts)

    def test_reject_charges_and_exhausted_allowance(self):
        for net, gross in [(0.01, 1), (0, 9)]:
            with self.subTest(net=net, gross=gross):
                self.responses[BILLING]['usageItems'] = [
                    dict(unitType='minutes', sku='actions_linux_arm', netAmount=net, grossAmount=gross)]
                with self.assertRaisesRegex(ValueError, 'paid usage|usage guard'):
                    self.invoke()
        self.assertFalse(self.posts)

    def test_status_filters_branch_and_sha_even_while_paused(self):
        self.paused.add(self.primary / 'PAUSE')
        del self.responses[BILLING]
        runs = [run_record(1, 'main'), run_record(2, sha=OTHER)]
        self.responses[WORKFLOW + '/runs?head_sha=' + HEAD + '&per_page=30'] = dict(workflow_runs=runs)
        self.assertIn('No run yet for ' + HEAD, self.invoke('--status'))
        runs.append(run_record(3))
        self.responses[REPO + '/actions/runs/3/jobs'] = dict(jobs=[
            dict(name='ARM', status='completed', conclusion='failure', html_url='job-url',
                 steps=[dict(name='compile', conclusion='failure')])])
        text = self.invoke('--status')
        self.assertIn(runs[2]['html_url'], text)
        self.assertIn('ARM completed failure', text)
        self.assertIn('Failed step compile', text)
        self.assertFalse(self.posts)
