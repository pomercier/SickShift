#
# This file is part of SickShift.
#
# SickShift is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# SickShift is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with SickShift.  If not, see <http://www.gnu.org/licenses/>.

import io
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import time
import traceback

# noinspection PyUnresolvedReferences
from six.moves import urllib
from six import string_types

import sickshift
from . import gh_api as github
from exceptions_helper import ex
from . import logger, notifiers, ui
from .scheduler import (Scheduler, Job)
from .piper import check_pip_outdated
from sg_helpers import cmdline_runner, get_url, tar_check_sanity

# noinspection PyUnreachableCode
if False:
    from typing import AnyStr, Optional, Tuple


OFFICIAL_OWNER = 'pomercier'
OFFICIAL_REPO = 'SickShift'
OFFICIAL_BRANCH = 'main'
OFFICIAL_UPDATE_REF = 'refs/sickshift/updates/main'
OFFICIAL_GIT_URL = 'https://github.com/pomercier/SickShift.git'
OFFICIAL_RELEASES = 'https://github.com/pomercier/SickShift/releases'
OFFICIAL_PYTHON_URL = 'https://raw.githubusercontent.com/pomercier/SickShift/main/sickshift/py_requirement.data'


class NoUpdateRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def container_install():
    return os.environ.get('SICKSHIFT_CONTAINER') == '1'


def log_output(output):
    # type: (Optional[AnyStr]) -> AnyStr
    """
    the output of a command as one log line, a list of all remote branches had a log line for each branch, which hid the
    lines before a restart on the log page, the log page shows the joined lines as lines again

    :param output: output of a command
    :return: the output lines joined by logger.JOINED_LINES
    """
    return logger.JOINED_LINES.join(_l.rstrip() for _l in (output or '').splitlines() if _l.strip())


def remote_web_url(remote_url):
    # type: (Optional[AnyStr]) -> AnyStr
    """
    :param remote_url: url of a git remote, e.g. git@gitlab.com:SickGear/SickGear.git
    :return: web page of the repo, a GitLab page ends with /- for the commit and compare pages that follow
    """
    found = re.search(r'^(?:\w+://)?(?:[^@/]+@)?([\w.-]+\.\w+)(?::\d+)?[:/](\S+?)(?:\.git)?/?$',
                      (remote_url or '').strip())
    if not found:
        return f"https://github.com/{OFFICIAL_OWNER}/{OFFICIAL_REPO}"
    # shortcut: /- for gitlab hosts only, other self hosted sites take their GitHub style path
    return f'https://{found.group(1)}/{found.group(2)}' + ('', '/-')['gitlab' in found.group(1)]


class PackagesUpdater(Job):

    def __init__(self):
        super(PackagesUpdater, self).__init__(self.job_run, kwargs={})

        self.install_type = 'Python package updates'

    def job_run(self, force=False):
        if not sickshift.EXT_UPDATES \
                and self.check_for_new_version(force) \
                and sickshift.UPDATE_PACKAGES_AUTO:
            msg = f'Automatic {self.install_type} enabled, restarting to update...'
            logger.log(msg)
            ui.notifications.message(msg)
            time.sleep(3)
            sickshift.restart(soft=False)

    def check_for_new_version(self, force=False):
        """
        Checks for available Python package installs/updates
        :param force: ignore the UPDATE_PACKAGES_NOTIFY setting
        :type force: bool
        :returns: True when package install/updates are available
        :rtype: bool
        """
        response = Scheduler.blocking_jobs()
        if response:
            logger.log(f'Update skipped because {response}', logger.DEBUG)
            return False

        if force and not sickshift.UPDATE_PACKAGES_MENU:
            logger.log(f'Checking not enabled from menu action for {self.install_type}')
            return False

        if not sickshift.UPDATE_PACKAGES_NOTIFY and not sickshift.UPDATE_PACKAGES_AUTO and not force:
            logger.log(f'Checking not enabled for {self.install_type}')
            return False

        logger.log(f'Checking for {self.install_type}{("", " (from menu)")[force]}')
        sickshift.UPDATES_TODO = check_pip_outdated(force)
        if not sickshift.UPDATES_TODO:
            msg = f'No {self.install_type} needed'
            logger.log(msg)

            if force:
                ui.notifications.message(msg)
            return False

        logger.log(f'Update(s) for {self.install_type} found {list(sickshift.UPDATES_TODO)}')

        # save updates_todo to config to be loaded after restart
        sickshift.save_config()

        if not sickshift.UPDATE_PACKAGES_AUTO:
            msg = '%s available &mdash; <a href="%s">Update Now</a>' % (
                    self.install_type, '%s/home/restart/?update_pkg=1&pid=%s' % (sickshift.WEB_ROOT, sickshift.PID))
            if None is sickshift.NEWEST_VERSION_STRING:
                sickshift.NEWEST_VERSION_STRING = ''
            if msg not in sickshift.NEWEST_VERSION_STRING:
                if sickshift.NEWEST_VERSION_STRING:
                    sickshift.NEWEST_VERSION_STRING += '<br>Also, '
                sickshift.NEWEST_VERSION_STRING += msg

        return True


class SoftwareUpdater(Job):
    """
    Version check class meant to run as a thread object with the sg scheduler.
    """

    def __init__(self):
        super(SoftwareUpdater, self).__init__(self.job_run, kwargs={})

        self._min_python = (100, 0)  # set default to absurdly high to prevent update
        self.install_type = self.find_install_type()

        if 'git' == self.install_type:
            self.updater = GitUpdateManager()
        elif 'source' == self.install_type:
            self.updater = SourceUpdateManager()
        else:
            self.updater = None

    @property
    def is_updatable(self):
        # type: (...) -> bool
        """
        test if the used Python version is greater or equal the required version and therefore, is update capable
        """
        self.get_python_requirement()
        return sys.version_info[:3] >= self.required_python

    @property
    def required_python(self):
        # type: (...) -> Tuple[int, int]
        """
        the required Python version that is update capable

        value is cached after first calling get_python_requirement()
        """
        return self._min_python

    def get_python_requirement(self):
        """
        get the required Python version from remote source
        """
        data = get_url(OFFICIAL_PYTHON_URL, failure_monitor=False, allow_redirects=False)
        try:
            self._min_python = (100, 0)  # set default to absurdly high to prevent update
            if isinstance(data, string_types):
                self._min_python = tuple(int(_v) for _v in data.splitlines()[0].split('.'))
        except (BaseException, Exception):
            pass

    def job_run(self, force=False):
        # set current branch version
        sickshift.BRANCH = self.get_branch()

        if not sickshift.EXT_UPDATES \
                and self.check_for_new_version(force) \
                and sickshift.UPDATE_AUTO \
                and sickshift.update_software_scheduler.action.update():
            msg = 'Automatic software updates enabled, restarting with updated...'
            logger.log(msg)
            ui.notifications.message(msg)
            time.sleep(3)
            sickshift.restart(soft=False)

    @staticmethod
    def find_install_type():
        """
        Determines how this copy of sg was installed.

        returns: type of installation. Possible values are:
            'git': running from source using git
            'source': running from source without git
        """
        return ('source', 'git')[os.path.exists(os.path.join(sickshift.PROG_DIR, '.git'))]

    def check_for_new_version(self, force=False):
        """
        Checks for a new software release
        :param force: ignore the UPDATE_NOTIFY setting
        :type force: bool
        :returns: True when a new software version is available
        :rtype: bool
        """

        if container_install() or sickshift.EXT_UPDATES:
            sickshift.NEWEST_VERSION_STRING = None
            if force:
                ui.notifications.message('Update SickShift using the official image (docker pull ghcr.io/pomercier/sickshift) or release: '
                                         + OFFICIAL_RELEASES)
            return False

        if not sickshift.UPDATE_NOTIFY and not sickshift.UPDATE_AUTO and not force:
            logger.log('Checking not enabled for software updates')
            return False

        if not self.is_updatable:
            self._log_cannot_update()
            return False

        # a check from the menu is at Info, a scheduled check has its result line
        (logger.debug, logger.log)[bool(force)](
            f'Checking for "{self.install_type}" software update{("", " (from menu)")[force]}')
        if not self.updater.need_update():
            sickshift.NEWEST_VERSION_STRING = None
            msg = f'No "{self.install_type}" software update needed'
            logger.log(msg)

            if force:
                ui.notifications.message(msg)
            return False

        self.updater.set_newest_text()

        return True

    def _log_cannot_update(self):
        if self._min_python >= (100, 0):
            logger.warning('Cannot update SickShift because minimum required Python version is not available')
        else:
            logger.error('Currently used Python version %s does not meet the minimum required %s' %
                         ('.'.join(['%s' % _v for _v in sys.version_info[:3]]),
                          '.'.join(['%s' % _v for _v in self.required_python])))

    def update(self):
        if container_install() or sickshift.EXT_UPDATES:
            logger.warning('Use the official SickShift release or Docker image; in-place updates are disabled.')
            return False
        self.updater.branch = OFFICIAL_BRANCH
        sickshift.BRANCH = OFFICIAL_BRANCH

        response = Scheduler.blocking_jobs()
        if response:
            logger.log(f'Update skipped because {response}', logger.DEBUG)
            return False

        if not self.is_updatable:
            self._log_cannot_update()
            return False

        # check for updates
        return self.updater.update()

    def fetch(self, pull_request):
        return False

    def list_remote_branches(self):
        return self.updater.list_remote_branches()

    def move_to_git_remote(self, branch):
        return 'git' == self.install_type and self.updater.move_to_git_remote(branch)

    def list_remote_pulls(self):
        return self.updater.list_remote_pulls()

    def get_branch(self):
        return self.updater.branch


class UpdateManager(object):
    @staticmethod
    def get_github_repo_user():
        return OFFICIAL_OWNER

    @staticmethod
    def get_github_repo():
        return OFFICIAL_REPO

    @staticmethod
    def get_update_url():
        return f'{sickshift.WEB_ROOT}/home/update/?pid={sickshift.PID}'

    @staticmethod
    def hand_over_snatch_cache():
        # the files are now of the version to run next; when it has no snatch.db, its provider_cache gets the kept
        # releases while this code still runs, and snatch.db keeps them for a return
        if not os.path.isfile(os.path.join(sickshift.PROG_DIR, 'sickshift', 'databases', 'snatch_db.py')):
            try:
                from .tvcache import export_provider_cache
                export_provider_cache()
            except (BaseException, Exception) as e:
                logger.error(f'Could not copy the snatch cache for the next version: {ex(e)}')


class GitUpdateManager(UpdateManager):
    def __init__(self):
        self.unsafe = False
        self._git_path = self._find_working_git()
        self.github_repo_user = self.get_github_repo_user()
        self.github_repo = self.get_github_repo()

        self.branch = OFFICIAL_BRANCH
        sickshift.BRANCH = OFFICIAL_BRANCH

        self._cur_commit_hash = None
        self._newest_commit_hash = None
        self._old_commit_hash = None
        self._old_branch = None
        self._num_commits_behind = 0
        self._num_commits_ahead = 0
        self._cur_pr_number = None

    def _find_working_git(self):

        logger.debug('Checking if git commands are available')

        main_git = (sickshift.GIT_PATH, 'git')[not sickshift.GIT_PATH]

        _, _, exit_status = self._git_version(main_git)

        if 0 == exit_status:
            logger.debug(f'Using: {main_git}')
            return main_git

        logger.debug(f'Git not found: {main_git}')

        # trying alternatives

        alt_git_paths = []

        # osx users who start sg from launchd have a broken path, so try a possible location
        if 'darwin' == platform.system().lower():
            alt_git_paths.append('/usr/local/git/bin/git')

        if 'windows' == platform.system().lower():
            if main_git != main_git.lower():
                alt_git_paths.append(main_git.lower())
            if sickshift.GIT_PATH:
                logger.debug(f'git.exe is missing, remove `git_path` from config.ini: {main_git}')
                if re.search(r' \(x86\)', main_git):
                    alt_git_paths.append(re.sub(r' \(x86\)', '', main_git))
                else:
                    alt_git_paths.append(re.sub('Program Files', 'Program Files (x86)', main_git))
                logger.debug(f'Until `git_path` is removed by a config.ini edit, trying: {alt_git_paths[-1]}')

        if alt_git_paths:
            logger.debug('Trying known alternative git locations')

            for cur_git_path in alt_git_paths:
                _, _, exit_status = self._git_version(cur_git_path)

                if 0 == exit_status:
                    logger.debug(f'Using: {cur_git_path}')
                    return cur_git_path
                logger.debug(f'Not using: {cur_git_path}')

        # Still haven't found a working git
        error_message = 'Unable to find your git executable - Shutdown SickShift and EITHER set git_path' \
                        ' in your config.ini OR delete your .git folder and run from source to enable updates.'
        sickshift.NEWEST_VERSION_STRING = error_message

    def _git_version(self, git_path):

        return self._run_git(['version'], git_path)

    def _run_git(self, arg_list, git_path=None, repeat=False, fail_ok=False):

        output = err = None
        exit_status = 1

        if None is git_path:
            git_path = self._git_path

        if not git_path:
            logger.error('No git specified, cannot use git commands')
            return output, err, exit_status

        cmd = ' '.join([git_path] + arg_list)

        try:
            logger.debug(f'Executing {cmd} with your shell in {sickshift.PROG_DIR}')
            output, err, exit_status = cmdline_runner([git_path] + arg_list, env={'LANG': 'en_US.UTF-8'})
            logger.debug(f'git output: {log_output(output)}')

        except OSError:
            logger.log(f'Failed command: {cmd}')

        except (BaseException, Exception) as e:
            logger.log(f'Failed command: {cmd}, {ex(e)}')

        if 0 == exit_status:
            logger.debug(f'Successful return: {cmd}')
            exit_status = 0
            self.unsafe = False

        elif 1 == exit_status:
            # a caller that expects a fail, and says why, has it logged only as debug
            (logger.error, logger.debug)[fail_ok](f'Failed: {cmd} returned: {output}')

        elif 128 == exit_status or 'fatal:' in (output or '') or err:
            output = output or ''
            if 'unsafe repository' not in output and 'fatal:' in output:
                try:
                    outp, err, exit_status = cmdline_runner([git_path] + ['rev-parse', 'HEAD'],
                                                            env={'LANG': 'en_US.UTF-8'})
                    if 'unsafe repository' in outp:
                        self.unsafe = True
                except (BaseException, Exception):
                    pass
            if 'unsafe repository' in output:
                self.unsafe = True
            if self.unsafe and not repeat:
                try:
                    outp, err, exit_status = cmdline_runner(
                        [git_path] + ['config', '--global', '--add',  'safe.directory',
                                      sickshift.PROG_DIR.replace('\\', '/')], env={'LANG': 'en_US.UTF-8'})
                    if 0 == exit_status:
                        return self._run_git(arg_list, git_path, repeat=True)
                except (BaseException, Exception):
                    pass
            exit_status = 128
            msg = f'Fatal: {cmd} returned: {output}'
            if 'develop' in output.lower() or 'main' in output.lower():
                logger.error(msg)
            else:
                logger.debug(msg)

        else:
            logger.error(f'Treat as error for now, command: {cmd} returned: {output}')

        return output, err, exit_status

    def _find_installed_version(self):
        """
        Attempts to find the currently installed version of SickShift.
        Uses git show to get commit version.
        Returns: True for success or False for failure
        """

        output, _, exit_status = self._run_git(['rev-parse', 'HEAD'])

        if 0 == exit_status and output:
            cur_commit_hash = output.strip()
            if not re.match(r'^[a-z0-9]+$', cur_commit_hash):
                logger.error("Output doesn't look like a hash, not using it")
                return False
            self._cur_commit_hash = cur_commit_hash
            sickshift.CUR_COMMIT_HASH = str(cur_commit_hash)
            return True
        return False

    def _find_installed_branch(self):
        output, _, exit_status = self._run_git(['symbolic-ref', '-q', 'HEAD'])
        if 0 == exit_status and output:
            branch = output.strip().replace('refs/heads/', '', 1)
            if branch:
                return branch

        return ''

    def _upstream_remote(self):
        """
        :return: the remote of the upstream branch of the checked out branch, when it is not the git remote setting
        """
        output, _, exit_status = self._run_git(
            ['config', '--get', f'branch.{self._find_installed_branch()}.remote'], fail_ok=True)
        remote = 0 == exit_status and (output or '').strip()
        if remote and remote not in ('.', sickshift.GIT_REMOTE):
            return remote

    def _stash_local_edits(self, why):
        # type: (AnyStr) -> bool
        """
        local edits of tracked files go on the git stash, before a change of the code would throw them away

        :param why: the change, for the stash message and the log
        :return: True when there is no local edit, or the edits are on the stash
        """
        # a merge an earlier update left part done has no edit of its own, it is ended, the edits before it stay
        _, _, exit_status = self._run_git(['rev-parse', '-q', '--verify', 'MERGE_HEAD'], fail_ok=True)
        if 0 == exit_status:
            self._run_git(['merge', '--abort'], fail_ok=True)
        edits, _, exit_status = self._run_git(['status', '--porcelain', '--untracked-files=no'], fail_ok=True)
        if 0 != exit_status:
            return False
        if not (edits or '').strip():
            return True
        # a stash needs a name, an install may have none set
        _, _, exit_status = self._run_git(['-c', 'user.name=SickGear', '-c', 'user.email=sickgear@localhost',
                                           'stash', 'push', '-m', f'SickGear local edits before {why}'])
        if 0 == exit_status:
            logger.log(f'Local edits are saved on the git stash before {why}, "git stash list" shows them')
            return True
        logger.error(f'Local edits could not be saved on the git stash, no {why}')
        return False

    def _from_earlier_remote(self):
        # type: (...) -> bool
        """
        a feature, hotfix or release branch rebuilt by a force push, as a fold, a reword or a reorder of its commits:
        each local commit, other than a merge an earlier update made, was in the remote branch at a tip it had before

        :return: True when the local branch has no commit of its own, so a reset to the remote branch loses nothing
        """
        # the tips the remote branch had, before and after each fetch, from the log file of its local copy, as the
        # tip at a clone is only in the first fetch line; newest first, few enough for a command line
        ref, _, exit_status = self._run_git(['rev-parse', '--symbolic-full-name', '@{upstream}'], fail_ok=True)
        if 0 != exit_status or not ref:
            return False
        path, _, exit_status = self._run_git(['rev-parse', '--git-path', f'logs/{ref.strip()}'], fail_ok=True)
        if 0 != exit_status or not path:
            return False
        path = path.strip()
        if not os.path.isabs(path):
            path = os.path.join(sickshift.PROG_DIR, path)
        try:
            with io.open(path, encoding='utf-8', errors='replace') as fh:
                lines = fh.read().splitlines()
        except (BaseException, Exception):
            return False
        earlier = list(dict.fromkeys(
            cur_hash for cur_line in reversed(lines) for cur_hash in cur_line.split()[:2]
            if re.match('^[0-9a-f]{40,64}$', cur_hash) and set(cur_hash) != {'0'}))[:200]
        if not earlier:
            return False
        own, _, exit_status = self._run_git(['rev-list', '--no-merges', 'HEAD', '--not', '@{upstream}'] + earlier,
                                            fail_ok=True)
        return 0 == exit_status and not (own or '').strip()

    def _check_github_for_update(self):
        """Compare HEAD exclusively with the official SickShift main branch."""
        self._num_commits_behind = self._num_commits_ahead = 0
        self._newest_commit_hash = None
        # Ignore configured remotes/upstreams; reject URL rewrites and HTTP redirects.
        url, _, status = self._run_git(['ls-remote', '--get-url', OFFICIAL_GIT_URL])
        if status or url != OFFICIAL_GIT_URL:
            logger.error('Refusing redirected SickShift update URL')
            return
        _, _, status = self._run_git(['-c', 'http.followRedirects=false', 'fetch',
                                      '--no-tags', '--no-write-fetch-head', OFFICIAL_GIT_URL,
                                      '+refs/heads/main:' + OFFICIAL_UPDATE_REF])
        if status:
            logger.error('Unable to contact official SickShift repository')
            return
        sha, _, status = self._run_git(['rev-parse', '--verify', OFFICIAL_UPDATE_REF + '^{commit}'])
        if status or not re.fullmatch(r'[0-9a-f]{40}', sha or ''):
            return
        counts, _, status = self._run_git(['rev-list', '--left-right', '--count', f'{sha}...HEAD'])
        if status or not re.fullmatch(r'\d+\s+\d+', counts or ''):
            return
        self._num_commits_behind, self._num_commits_ahead = map(int, counts.split())
        self._newest_commit_hash = sha

    def set_newest_text(self):
        # if we're up-to-date then don't set this
        newest_text = None
        url = f"https://github.com/{OFFICIAL_OWNER}/{OFFICIAL_REPO}"

        if self._num_commits_ahead:
            newest_text = f'Local branch is ahead of {self.branch}. Automatic update not possible.'
            logger.error(newest_text)

        elif 0 < self._num_commits_behind:

            if self._newest_commit_hash:
                url += f'/compare/{self._cur_commit_hash}...{self._newest_commit_hash}'
            else:
                url += '/commits/'

            newest_text = 'There is a <a href="%s" onclick="window.open(this.href); return !1;">newer' \
                          ' version available</a> (you\'re %s commit%s behind) &mdash; <a href="%s">Update Now</a>' % \
                          (url, self._num_commits_behind,
                           ('', 's')[1 < self._num_commits_behind], self.get_update_url())

        elif self._cur_pr_number and (self._cur_commit_hash != self._newest_commit_hash):
            url += f'/commit/{self._newest_commit_hash}'

            newest_text = 'There is a <a href="%s" onclick="window.open(this.href); return !1;">newer' \
                          ' version available</a> &mdash; <a href="%s">Update Now</a>' % (url, self.get_update_url())

        sickshift.NEWEST_VERSION_STRING = newest_text

    def need_update(self):
        self.branch = OFFICIAL_BRANCH
        if self._find_installed_branch() != OFFICIAL_BRANCH:
            logger.warning('Only the official SickShift main branch supports automatic updates')
            return False
        if not self._find_installed_version():
            return False
        self._check_github_for_update()
        return bool(self._newest_commit_hash and self._num_commits_behind and not self._num_commits_ahead)

    @staticmethod
    def _is_python_supported():
        """
        check for required python version on current install
        """
        try:
            with open(os.path.join(sickshift.PROG_DIR, 'sickshift', 'py_requirement.data'), 'rt') as f:
                data = f.read()
        except (BaseException, Exception):
            return False
        if isinstance(data, string_types):
            try:
                min_python = tuple(int(_v) for _v in data.splitlines()[0].split('.'))
            except (BaseException, Exception):
                min_python = (100, 0)  # set default to absurdly high to prevent update
            return min_python <= sys.version_info[:3]
        return False

    def update(self):
        """Only fast-forward a clean main checkout to a verified SickShift commit."""
        if container_install() or sickshift.EXT_UPDATES or not self.need_update():
            return False
        status, _, code = self._run_git(['status', '--porcelain', '--untracked-files=no'])
        if code or status:
            logger.warning('SickShift update postponed: local tracked changes must be preserved')
            return False
        target = self._newest_commit_hash
        requirement, _, code = self._run_git(['show', target + ':sickshift/py_requirement.data'])
        try:
            if code or tuple(map(int, requirement.splitlines()[0].split('.'))) > sys.version_info[:3]:
                return False
        except (AttributeError, ValueError, IndexError):
            return False
        _, _, code = self._run_git(['merge', '--ff-only', target])
        if code:
            return False
        self._find_installed_version()
        sickshift.CUR_COMMIT_BRANCH = OFFICIAL_BRANCH
        notifiers.notify_git_update(sickshift.CUR_COMMIT_HASH or '')
        return True

    @staticmethod
    def list_remote_branches():
        return [OFFICIAL_BRANCH]

    @staticmethod
    def list_remote_pulls():
        return []

    @staticmethod
    def fetch(pull_request):
        return False

    def get_cur_pr_number(self):
        try:
            pull_number = int(self.branch.split('/')[1])
        except (BaseException, Exception):
            pull_number = None

        return pull_number


class SourceUpdateManager(UpdateManager):
    def __init__(self):
        self.github_repo_user = self.get_github_repo_user()
        self.github_repo = self.get_github_repo()

        self.branch = OFFICIAL_BRANCH

        self._cur_commit_hash = sickshift.CUR_COMMIT_HASH
        self._newest_commit_hash = None
        self._num_commits_behind = 0

    @staticmethod
    def _find_installed_branch():
        if '' == sickshift.CUR_COMMIT_BRANCH:
            return 'main'
        return sickshift.CUR_COMMIT_BRANCH

    def need_update(self):
        self.branch = OFFICIAL_BRANCH
        self._check_github_for_update()
        return bool(self._newest_commit_hash and
                    (not self._cur_commit_hash or self._num_commits_behind > 0))

    def _check_github_for_update(self):
        self._num_commits_behind = 0
        self._newest_commit_hash = None
        gh = github.GitHub(OFFICIAL_OWNER, OFFICIAL_REPO, OFFICIAL_BRANCH)
        try:
            commits = gh.commits()
            sha = commits[0]['sha']
            if not re.fullmatch(r'[0-9a-f]{40}', sha):
                return
            if self._cur_commit_hash == sha:
                self._newest_commit_hash = sha
                return
            if self._cur_commit_hash:
                compared = gh.compare(base=self._cur_commit_hash, head=sha)
                if compared.get('status') != 'ahead':
                    return
                self._num_commits_behind = int(compared['ahead_by'])
            self._newest_commit_hash = sha
        except (IndexError, KeyError, TypeError, ValueError, AttributeError):
            logger.warning('Unable to verify update against official SickShift repository')

    def set_newest_text(self):

        # if we're up-to-date then don't set this
        newest_text = None

        if not self._cur_commit_hash:
            logger.debug("Unknown current version number, don't know if we should update or not")

            newest_text = 'Unknown current version number: If you\'ve never used the SickShift upgrade system' \
                          ' before then current version is not set. &mdash; <a href="%s">Update Now</a>' \
                          % self.get_update_url()

        elif 0 < self._num_commits_behind:
            url = f'https://github.com/{self.github_repo_user}/{self.github_repo}'
            if self._newest_commit_hash:
                url += f'/compare/{self._cur_commit_hash}...{self._newest_commit_hash}'
            else:
                url += '/commits/'

            newest_text = 'There is a <a href="%s" onclick="window.open(this.href); return false;">newer' \
                          ' version available</a> (you\'re %s commit%s behind) &mdash; <a href="%s">Update Now</a>' \
                          % (url, self._num_commits_behind,
                             ('', 's')[1 < self._num_commits_behind], self.get_update_url())

        sickshift.NEWEST_VERSION_STRING = newest_text

    def update(self):
        """
        Downloads the latest source tarball from GitHub and installs it over the existing version.
        """

        if container_install() or sickshift.EXT_UPDATES or not self.need_update():
            return False
        target = self._newest_commit_hash
        tar_download_url = f'https://codeload.github.com/{OFFICIAL_OWNER}/{OFFICIAL_REPO}/tar.gz/{target}'

        try:
            # prepare the update dir
            sg_update_dir = os.path.join(sickshift.PROG_DIR, 'sg-update')

            if os.path.isdir(sg_update_dir):
                logger.log(f'Clearing out update folder {sg_update_dir} before extracting')
                shutil.rmtree(sg_update_dir)

            logger.log(f'Creating update folder {sg_update_dir} before extracting')
            os.makedirs(sg_update_dir)

            # retrieve file
            logger.log(f'Downloading update from {tar_download_url!r}')
            tar_download_path = os.path.join(sg_update_dir, 'sg-update.tar')
            opener = urllib.request.build_opener(NoUpdateRedirects())
            with opener.open(tar_download_url, timeout=60) as response:
                if response.geturl() != tar_download_url:
                    logger.error('Refusing redirected SickShift source archive')
                    return False
                with open(tar_download_path, 'wb') as destination:
                    shutil.copyfileobj(response, destination)

            if not os.path.isfile(tar_download_path):
                logger.error(f'Unable to retrieve new version from {tar_download_url}, can\'t update')
                return False

            if not tarfile.is_tarfile(tar_download_path):
                logger.error(f'Retrieved version from {tar_download_url} is corrupt, can\'t update')
                return False

            # extract to sg-update dir
            logger.log(f'Extracting file {tar_download_path}')
            with tarfile.open(tar_download_path) as tar:
                tar_check_sanity(tar, sg_update_dir)
                tar.extractall(sg_update_dir)

            # delete .tar.gz
            logger.log(f'Deleting file {tar_download_path}')
            os.remove(tar_download_path)

            # find update dir name
            update_dir_contents = [x for x in os.listdir(sg_update_dir) if
                                   os.path.isdir(os.path.join(sg_update_dir, x))]
            if update_dir_contents != [f'{OFFICIAL_REPO}-{target}']:
                logger.error(f'Invalid update data, update failed: {update_dir_contents}')
                return False
            content_dir = os.path.join(sg_update_dir, update_dir_contents[0])
            with open(os.path.join(content_dir, 'sickshift', 'py_requirement.data'), encoding='utf-8') as req:
                if tuple(map(int, req.readline().strip().split('.'))) > sys.version_info[:3]:
                    logger.error('The official update requires a newer Python version')
                    return False
            if not os.path.isfile(os.path.join(content_dir, 'sickshift.py')):
                logger.error('The official SickShift archive is missing its entry point')
                return False

            # walk temp folder and move files to main folder
            logger.log(f'Moving files from {content_dir} to {sickshift.PROG_DIR}')
            for dirname, dirnames, filenames in os.walk(content_dir):
                dirname = dirname[len(content_dir) + 1:]
                for curfile in filenames:
                    old_path = os.path.join(content_dir, dirname, curfile)
                    new_path = os.path.join(sickshift.PROG_DIR, dirname, curfile)

                    # Avoid DLL access problem on WIN32/64
                    # These files needing to be updated manually
                    # or find a way to kill the access from memory
                    if curfile in ('unrar.dll', 'unrar64.dll'):
                        try:
                            os.chmod(new_path, stat.S_IWRITE)
                            os.remove(new_path)
                            os.renames(old_path, new_path)
                        except (BaseException, Exception) as e:
                            logger.debug(f'Unable to update {new_path}: {ex(e)}')
                            os.remove(old_path)  # Trash the updated file without moving in new path
                        continue

                    if os.path.isfile(new_path):
                        os.remove(new_path)
                    os.renames(old_path, new_path)

            self._cur_commit_hash = sickshift.CUR_COMMIT_HASH = target
            sickshift.CUR_COMMIT_BRANCH = self.branch

        except (BaseException, Exception) as e:
            logger.error(f'Error while trying to update: {ex(e)}')
            logger.debug(f'Traceback: {traceback.format_exc()}')
            return False

        self.hand_over_snatch_cache()

        # Notify update successful
        notifiers.notify_git_update(sickshift.NEWEST_VERSION_STRING)

        return True

    def list_remote_branches(self):
        return [OFFICIAL_BRANCH]

    @staticmethod
    def list_remote_pulls():
        # we don't care about testers that don't use git
        return []
