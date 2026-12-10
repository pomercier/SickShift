import sys
import unittest
from unittest.mock import patch, Mock, call
import os
from os.path import abspath, dirname, join

sys.path.insert(1, abspath(join(dirname(__file__), '..')))
sys.path.insert(1, abspath(join(dirname(__file__), '..', 'lib')))

from sickshift import logger
from sickshift.version_checker import log_output, GitUpdateManager, SourceUpdateManager, SoftwareUpdater, OFFICIAL_GIT_URL, OFFICIAL_PYTHON_URL, OFFICIAL_UPDATE_REF
import sickshift


class LogOutputTests(unittest.TestCase):
    """ the output of a git command is one line in the log file, the log page splits it into its lines again """

    def test_one_line(self):
        self.assertEqual('7d0d5a0', log_output('7d0d5a0\n'))

    def test_lines_joined(self):
        self.assertEqual(f'a\tx{logger.JOINED_LINES}b', log_output('a\tx\n\nb\n'))
        self.assertEqual(' \\n ', logger.JOINED_LINES)

    def test_all_output_kept(self):
        heads = ''.join(f'{_n:040x}\trefs/heads/feature/Branch{_n}\n' for _n in range(32))
        result = log_output(heads)
        self.assertNotIn('\n', result)
        self.assertEqual(heads.splitlines(), result.split(logger.JOINED_LINES))

    def test_no_output(self):
        self.assertEqual('', log_output(None))
        self.assertEqual('', log_output(''))


class OfficialUpdateTests(unittest.TestCase):
    sha = 'a' * 40
    old = 'b' * 40

    def make_git(self):
        with patch.object(GitUpdateManager, '_find_working_git', return_value='git'):
            return GitUpdateManager()

    def test_git_ignores_legacy_remote_and_tracking_branch(self):
        updater = self.make_git()
        updater._run_git = Mock(side_effect=[
            ('refs/heads/main', '', 0), (self.old, '', 0),
            (OFFICIAL_GIT_URL, '', 0), ('', '', 0),
            (self.sha, '', 0), ('64\t0', '', 0)])
        with patch.object(sickshift, 'GIT_REMOTE', 'upstream'):
            self.assertTrue(updater.need_update())
        self.assertIn(call(['-c', 'http.followRedirects=false', 'fetch', '--no-tags',
                            '--no-write-fetch-head', OFFICIAL_GIT_URL, '+refs/heads/main:' + OFFICIAL_UPDATE_REF]), updater._run_git.call_args_list)
        self.assertIn(call(['rev-parse', '--verify', OFFICIAL_UPDATE_REF + '^{commit}']), updater._run_git.call_args_list)
        updater.set_newest_text()
        self.assertIn('github.com/pomercier/SickShift/compare/', sickshift.NEWEST_VERSION_STRING)
        self.assertIn('64 commits behind', sickshift.NEWEST_VERSION_STRING)

    def test_redirect_rejected_and_previous_hash_cleared(self):
        updater = self.make_git()
        updater._newest_commit_hash = self.sha
        updater._run_git = Mock(return_value=('https://example.invalid/other.git', '', 0))
        updater._check_github_for_update()
        self.assertIsNone(updater._newest_commit_hash)
        self.assertEqual(1, updater._run_git.call_count)

    def test_git_dirty_checkout_is_not_overwritten(self):
        updater = self.make_git()
        updater.need_update = Mock(return_value=True)
        updater._run_git = Mock(return_value=(' M file.py', '', 0))
        with patch.object(sickshift, 'EXT_UPDATES', False):
            self.assertFalse(updater.update())
        updater._run_git.assert_called_once_with(['status', '--porcelain', '--untracked-files=no'])

    def test_git_fast_forward_verified_commit(self):
        updater = self.make_git()
        updater.need_update = Mock(return_value=True)
        updater._newest_commit_hash = self.sha
        updater._run_git = Mock(side_effect=[('', '', 0), ('3.10', '', 0), ('', '', 0), (self.sha, '', 0)])
        with patch.object(sickshift, 'EXT_UPDATES', False), patch('sickshift.version_checker.notifiers.notify_git_update'):
            self.assertTrue(updater.update())
        self.assertIn(call(['merge', '--ff-only', self.sha]), updater._run_git.call_args_list)

    def test_source_compare_and_network_failure(self):
        with patch.object(sickshift, 'CUR_COMMIT_HASH', self.old), patch('sickshift.version_checker.github.GitHub') as gh:
            updater = SourceUpdateManager()
            gh.return_value.commits.return_value = [{'sha': self.sha}]
            gh.return_value.compare.return_value = {'status': 'ahead', 'ahead_by': 7}
            self.assertTrue(updater.need_update())
            gh.assert_called_with('pomercier', 'SickShift', 'main')
            gh.return_value.compare.assert_called_with(base=self.old, head=self.sha)
            gh.return_value.commits.return_value = []
            self.assertFalse(updater.need_update())
            self.assertIsNone(updater._newest_commit_hash)

    def test_source_unknown_revision_requires_valid_official_response(self):
        with patch.object(sickshift, 'CUR_COMMIT_HASH', ''), patch('sickshift.version_checker.github.GitHub') as gh:
            updater = SourceUpdateManager()
            gh.return_value.commits.return_value = []
            self.assertFalse(updater.need_update())
            gh.return_value.commits.return_value = [{'sha': self.sha}]
            self.assertTrue(updater.need_update())

    def test_python_requirement_is_from_sickshift(self):
        with patch.object(SoftwareUpdater, 'find_install_type', return_value='source'), patch('sickshift.version_checker.get_url', return_value='3.10') as get:
            updater = SoftwareUpdater()
            self.assertTrue(updater.is_updatable)
            get.assert_called_once_with(OFFICIAL_PYTHON_URL, failure_monitor=False, allow_redirects=False)

    def test_container_cannot_self_update(self):
        with patch.dict(os.environ, {'SICKSHIFT_CONTAINER': '1'}), patch.object(SoftwareUpdater, 'find_install_type', return_value='source'), patch('sickshift.version_checker.ui.notifications.message') as msg:
            updater = SoftwareUpdater()
            updater.updater.need_update = Mock()
            self.assertFalse(updater.check_for_new_version(force=True))
            self.assertFalse(updater.update())
            updater.updater.need_update.assert_not_called()
            self.assertIn('github.com/pomercier/SickShift/releases', msg.call_args.args[0])

    def test_runtime_software_update_routes_cannot_reference_upstream(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for path in ('sickshift/version_checker.py', 'sickshift/db.py', 'gui/slick/interfaces/default/config.tmpl'):
            with self.subTest(path=path):
                content = (root / path).read_text(encoding='utf-8').lower()
                self.assertNotIn('github.com/sickgear/', content)
                self.assertNotIn('githubusercontent.com/sickgear/', content)
        self.assertNotIn('exec(module', (root / 'sickshift/db.py').read_text(encoding='utf-8'))
        self.assertEqual('pomercier', GitUpdateManager.get_github_repo_user())
        self.assertEqual('SickShift', GitUpdateManager.get_github_repo())


if '__main__' == __name__:
    unittest.main()
