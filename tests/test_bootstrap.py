"""Test the SSH bootstrap with a pseudo-terminal and no network or privileged commands."""
import os
from pathlib import Path
import pty
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / 'go').read_text().rpartition('\nmain "$@"')[0]
MANUAL = (ROOT / 'README.md').read_text().split('## 手动下载管理脚本', 1)[1].split('```bash\n')[1].split('```')[0]
STUBS = r'''
git() {
  if [[ $1 == clone ]]; then
    echo "CLONE ${*: -2}"
    [[ $scenario != offline ]] || return 1
    command git -c "url.$fixture.insteadOf=https://github.com/Saberiiy/genlinks.git" "$@"
    if [[ $scenario == corrupt ]]; then echo bad >> "$checkout/genlinks.sh"; fi
  else
    command git "$@"
  fi
}
as_root() {
  [[ $1 == bash && $2 == "$checkout/genlinks.sh" && $3 == install && $# == 3 ]] || return 1
  read -r answer
  echo "INSTALL $answer"
  cat "$2"
  [[ $scenario != failed_install ]]
}
export GIT_ALLOW_PROTOCOL=file
scenario=$1
fixture=$2
main
'''


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git('init', '-q', '-b', 'main')
        self.commit('first')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                                        '-c', 'commit.gpgSign=false', '-c', 'core.hooksPath=/dev/null',
                                        *args], cwd=self.repo, text=True).strip()

    def commit(self, label):
        (self.repo / 'genlinks.sh').write_text(f'# {label}\n')
        self.git('add', 'genlinks.sh')
        self.git('commit', '-qm', label)
        return self.git('rev-parse', 'HEAD')

    def launch(self, answers, scenario='ok'):
        master, terminal = pty.openpty()
        try:
            os.write(master, answers.encode())
            result = subprocess.run(['bash', '-c', LAUNCHER + STUBS, 'go', scenario, self.repo.as_uri()], cwd=ROOT,
                                    stdin=terminal, capture_output=True, text=True, timeout=6)
        finally:
            os.close(terminal)
            os.close(master)
        first = next(line for line in result.stdout.splitlines() if line.startswith('CLONE '))
        self.assertEqual(first.split()[1], 'https://github.com/Saberiiy/genlinks.git')
        self.assertFalse(Path(first.split()[2]).exists())
        return result

    def test_clone_verify_and_keep_first_answer_for_system_preparation(self):
        result = self.launch('yes\nno\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('INSTALL yes\n', result.stdout)
        self.assertLess(result.stdout.index(self.git('rev-parse', 'main')[:12]), result.stdout.index('INSTALL '))

    def test_next_launch_follows_updated_main_even_with_another_default_branch(self):
        self.assertIn('# first', self.launch('n\n').stdout)
        revision = self.commit('second')
        self.git('checkout', '-qb', 'other', 'HEAD~1')
        result = self.launch('n\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(revision[:12], result.stdout)
        self.assertIn('# second', result.stdout)

    def test_blank_first_answer_is_passed_to_installer(self):
        result = self.launch('\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('INSTALL \n', result.stdout)

    def test_clone_and_content_failures_stop_before_install(self):
        for scenario in ('offline', 'corrupt'):
            result = self.launch('n\n', scenario)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('INSTALL ', result.stdout)

    def test_preserves_failure_status(self):
        result = self.launch('n\n', 'failed_install')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('INSTALL ', result.stdout)

    def test_rejects_pipe_before_clone(self):
        result = subprocess.run(['bash', ROOT / 'go'], input='node.example.com\n',
                                capture_output=True, text=True, timeout=6)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('交互式', result.stderr)


class ManualDownloadTests(unittest.TestCase):
    def test_download_from_main_replaces_only_after_success(self):
        stub = r'''
curl() {
  [[ $2 == https://raw.githubusercontent.com/Saberiiy/genlinks/main/genlinks.sh && $3 == -o ]] || return 1
  printf '%s' "$body" > "$4"
  return "$status"
}
'''
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'genlinks.sh'
            script.write_text('# original')
            for body, status in [('# partial', 18), ('', 0), ('if', 0), ('# latest', 0)]:
                result = subprocess.run(['bash', '-c', stub + MANUAL], cwd=directory, capture_output=True,
                                        env=dict(os.environ, body=body, status=str(status)), timeout=5)
                ok = body == '# latest'
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                self.assertEqual(script.read_text(), body if ok else '# original')
                self.assertEqual(list(Path(directory).iterdir()), [script])
