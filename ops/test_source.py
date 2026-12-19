import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import feedback
import loop
from . import source, summary


class PrimaryReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.main = base/'main'
        self.branch = base/'branch'
        (self.main/'.git').mkdir(parents=True)
        (self.main/'archive/1216-omni').mkdir(parents=True)
        (self.main/'archive/1216-omni/manifest.json').write_text('{}')
        (self.main/'runs').mkdir()
        self.lock = self.main/'runs/.lock'
        self.lock.touch()
        self.branch.mkdir()
        git = patch.object(source.subprocess, 'check_output', return_value=str(self.main/'.git'))
        self.git = git.start()
        self.addCleanup(git.stop)

    def test_reader_only_locks_and_saves_to_worktree(self):
        with source.primary_archive() as primary:
            self.assertEqual(primary, self.main)
            with self.lock.open('rb') as other, self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(summary,'collect',return_value={}) as collect, \
                    patch.object(summary,'review_queue',return_value=[]), \
                    patch.object(summary,'render',return_value='ok'):
                out = summary.refresh(self.branch, source_root=primary)
                collect.assert_called_once_with(self.main, feedback.load(summary.POLICY))
        self.assertEqual(list((self.main/'runs').iterdir()), [self.lock])
        self.assertEqual(out.parent, self.branch/'runs/ops')
        self.assertEqual(feedback.load(out)['code']['feedback.py'],loop.digest(loop.ROOT/'feedback.py'))
        with self.lock.open('rb') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_pause_busy_missing_and_same_tree(self):
        with self.lock.open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError,'采集'), source.primary_archive():
                self.fail()
        self.lock.unlink()
        with self.assertRaises(FileNotFoundError), source.primary_archive():
            self.fail()
        self.assertFalse(self.lock.exists())
        (self.main/'PAUSE').touch()
        with self.assertRaisesRegex(ValueError,'暂停'), source.primary_archive():
            self.fail()
        self.git.return_value = '.git'
        with self.assertRaisesRegex(ValueError,'独立工作树'), source.primary_archive():
            self.fail()

    def test_arrival_uses_selected_data_root(self):
        folder = self.branch/'fixture'
        folder.mkdir()
        (folder/'result.json').write_text('{"state":"ok","groups":{}}')
        src = self.main.parent/'tests/omni_gil/size16/E'
        src.mkdir(parents=True)
        with patch('omni.arrival.analyze', return_value={'groups':{}}) as analyze:
            feedback.measure(folder, dict(kind='codex',name='arrival'), source_root=self.main)
            analyze.assert_called_once_with(src, self.main/'archive/1216-omni/source.json')
