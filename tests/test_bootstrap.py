"""Test the SSH bootstrap with a pseudo-terminal and no network or privileged commands."""
import os
from pathlib import Path
import pty
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / 'go').read_text().rpartition('\nmain "$@"')[0]
STUBS = r'''
git() {
  case $1 in
    clone)
      echo "CLONE ${*: -2}"
      cp "$source_file" "$checkout/genliks.sh"
      if [[ $scenario == corrupt ]]; then echo bad >> "$checkout/genliks.sh"; fi
      ;;
    cat-file) return 1 ;;
    fetch) [[ $scenario != offline ]] ;;
    checkout) echo "REV ${!#}" ;;
    *) return 1 ;;
  esac
}
as_root() {
  [[ $1 == bash && $2 == "$checkout/genliks.sh" && $3 == install && $# == 4 ]] || return 1
  read -r answer
  echo "INSTALL $4 $answer"
  [[ $scenario != failed_install ]]
}
source_file=$PWD/genliks.sh
scenario=$1
main
'''


class BootstrapTests(unittest.TestCase):
    def launch(self, answers, scenario='ok'):
        master, terminal = pty.openpty()
        try:
            os.write(master, answers.encode())
            result = subprocess.run(['bash', '-c', LAUNCHER + STUBS, 'go', scenario], cwd=ROOT,
                                    stdin=terminal, capture_output=True, text=True, timeout=6)
        finally:
            os.close(terminal)
            os.close(master)
        first = next(line for line in result.stdout.splitlines() if line.startswith('CLONE '))
        self.assertEqual(first.split()[1], 'https://github.com/Saberiiy/genliks.git')
        self.assertFalse(Path(first.split()[2]).exists())
        return result

    def test_clone_verify_and_keep_stdin_for_menu(self):
        result = self.launch('node.example.com\n4\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('INSTALL node.example.com 4', result.stdout)
        self.assertLess(result.stdout.index('REV '), result.stdout.index('INSTALL '))

    def test_cancel_and_option_input_never_install(self):
        for answer, status in [('\n', 0), ('--update\n', 1)]:
            result = self.launch(answer)
            self.assertEqual(result.returncode, status)
            self.assertNotIn('INSTALL ', result.stdout)

    def test_fetch_and_digest_failures_stop_before_install(self):
        for scenario in ('offline', 'corrupt'):
            result = self.launch('node.example.com\n1\n', scenario)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('INSTALL ', result.stdout)

    def test_preserves_failure_status(self):
        result = self.launch('node.example.com\n1\n', 'failed_install')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('INSTALL ', result.stdout)

    def test_rejects_pipe_before_clone(self):
        result = subprocess.run(['bash', ROOT / 'go'], input='node.example.com\n',
                                capture_output=True, text=True, timeout=6)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('交互式', result.stderr)
