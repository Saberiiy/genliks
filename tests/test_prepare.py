"""Exercise host checks and maintenance without touching the host network or package manager."""
import contextlib
import io
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'genliks.sh'
source = SCRIPT.read_text().split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
app = types.ModuleType('genliks')
exec(compile(source, str(SCRIPT), 'exec'), app.__dict__)


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(self.output))
        directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for key in ('CONGESTION', 'AVAILABLE', 'BBR_CONF', 'REBOOT'):
            self.stack.enter_context(patch.object(app, key, directory / key))
        app.CONGESTION.write_text('cubic\n')
        app.AVAILABLE.write_text('reno cubic bbr\n')
        self.run_command = self.stack.enter_context(patch.object(app.subprocess, 'run'))
        self.tty = self.stack.enter_context(patch.object(app.sys.stdin, 'isatty', return_value=False))
        self.args = types.SimpleNamespace(action='install', update=False, bbr=False, protocols=['ss'])

    def test_check_runs_without_starting_maintenance(self):
        with patch.object(app.sys, 'argv', ['genliks.sh', 'check', '--protocols', 'ss']), \
                patch.object(app, 'report', return_value=['8388/tcp']) as report, \
                patch.object(app, 'manage') as manage:
            app.main()
        report.assert_called_once_with(['ss'])
        manage.assert_not_called()

    def test_maintenance_flags_do_not_apply_to_read_only_actions(self):
        for action in ('check', 'export', 'render'):
            for option in ('--update', '--bbr'):
                with self.subTest(action=action, option=option):
                    args = ['genliks.sh', action, option]
                    if action == 'render':
                        args.extend(['node.example', 'preview'])
                    with patch.object(app.sys, 'argv', args), self.assertRaises(SystemExit) as exit_code:
                        app.main()
                    self.assertEqual(exit_code.exception.code, 2)
        self.run_command.assert_not_called()

    def test_bbr_is_idempotent_and_does_not_change_qdisc(self):
        app.enable_bbr()
        self.assertEqual(app.CONGESTION.read_text(), 'bbr\n')
        self.assertEqual(app.BBR_CONF.read_text(), app.BBR_CONTENT)
        self.assertEqual(app.BBR_CONF.stat().st_mode & 0o777, 0o644)
        before = app.BBR_CONF.stat().st_mtime_ns
        app.enable_bbr()
        self.assertEqual(app.BBR_CONF.stat().st_mtime_ns, before)
        self.assertNotIn('qdisc', app.BBR_CONF.read_text())
        self.run_command.assert_not_called()

    def test_load_module_and_confirm_kernel_support(self):
        app.AVAILABLE.write_text('cubic')
        with patch.object(app, 'probe', return_value='') as load:
            with self.assertRaisesRegex(ValueError, 'tcp_bbr'):
                app.enable_bbr()
            load.assert_called_once_with('modprobe', 'tcp_bbr')
            self.assertFalse(app.BBR_CONF.exists())
            self.assertEqual(app.CONGESTION.read_text(), 'cubic\n')
            load.side_effect = lambda *_: app.AVAILABLE.write_text('cubic bbr')
            app.enable_bbr()
            self.assertTrue(app.BBR_CONF.exists())

    def test_foreign_files_and_symlinks_are_preserved(self):
        app.BBR_CONF.write_text('custom')
        with self.assertRaises(ValueError):
            app.enable_bbr()
        self.assertEqual(app.BBR_CONF.read_text(), 'custom')
        app.BBR_CONF.unlink()
        app.BBR_CONF.symlink_to(app.AVAILABLE)
        with self.assertRaises(ValueError):
            app.enable_bbr()
        self.assertEqual(app.CONGESTION.read_text(), 'cubic\n')
        self.assertEqual(app.AVAILABLE.read_text(), 'reno cubic bbr\n')

    def test_persistence_error_rolls_back_runtime(self):
        with patch.object(app.os, 'fsync', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                app.enable_bbr()
        self.assertFalse(app.BBR_CONF.exists())
        self.assertEqual(app.CONGESTION.read_text(), 'cubic\n')

    @patch.object(app, 'report', return_value=[])
    def test_noninteractive_defaults_are_read_only(self, report):
        with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
            self.assertTrue(app.prepare(self.args))
        report.assert_called_once_with(['ss'])
        self.run_command.assert_not_called()
        self.assertFalse(app.BBR_CONF.exists())

    @patch.object(app, 'report', return_value=[])
    def test_prompt_defaults_and_cancel(self, report):
        self.tty.return_value = True
        with patch('builtins.input', side_effect=['', '', '']):
            self.assertTrue(app.prepare(self.args))
        self.run_command.assert_not_called()
        self.assertFalse(app.BBR_CONF.exists())
        with patch('builtins.input', side_effect=['n', 'y', 'n']):
            self.assertFalse(app.prepare(self.args))
        self.assertTrue(app.BBR_CONF.exists())
        self.run_command.assert_not_called()

    @patch.object(app, 'report', return_value=[])
    def test_explicit_bbr_is_independent_of_update(self, report):
        self.args.action = 'prepare'
        self.args.bbr = True
        self.tty.return_value = True
        with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
            app.prepare(self.args)
        self.run_command.assert_not_called()
        self.assertTrue(app.BBR_CONF.exists())

    @patch.object(app, 'report', return_value=[])
    def test_update_only_and_reboot_notice(self, report):
        self.args.update = True
        app.REBOOT.touch()
        self.assertTrue(app.prepare(self.args))
        update, upgrade = self.run_command.call_args_list
        self.assertEqual(update.args[0], ['apt-get', '-o', 'APT::Update::Error-Mode=any', 'update'])
        self.assertIn('--no-remove', upgrade.args[0])
        self.assertIn('--with-new-pkgs', upgrade.args[0])
        self.assertEqual(upgrade.args[0][-1], 'upgrade')
        self.assertIn('-y', upgrade.args[0])
        self.assertIn('需要重启', self.output.getvalue())
        self.assertFalse(app.BBR_CONF.exists())
        self.tty.return_value = True
        app.prepare(self.args)
        self.assertNotIn('-y', self.run_command.call_args.args[0])

    @patch.object(app, 'report', return_value=[])
    def test_apt_failure_stops_before_bbr_or_deployment(self, report):
        self.args.update = self.args.bbr = True
        self.run_command.side_effect = subprocess.CalledProcessError(100, 'apt-get')
        with self.assertRaises(subprocess.CalledProcessError):
            app.prepare(self.args)
        self.assertEqual(self.run_command.call_count, 1)
        self.assertFalse(app.BBR_CONF.exists())

    @patch.object(app, 'report', return_value=['8388/tcp'])
    def test_busy_port_blocks_install_but_not_preparation(self, report):
        self.args.bbr = True
        with self.assertRaisesRegex(ValueError, '8388/tcp'):
            app.prepare(self.args)
        self.assertFalse(app.BBR_CONF.exists())
        self.args.action = 'prepare'
        self.assertTrue(app.prepare(self.args))

    @patch.object(app, 'report', return_value=[])
    def test_bbr_failure_reported_when_optional(self, report):
        self.args.bbr = True
        app.AVAILABLE.write_text('cubic')
        with patch.object(app, 'probe', return_value=None):
            self.assertTrue(app.prepare(self.args))
            self.assertIn('BBR 设置失败', self.output.getvalue())
            self.args.action = 'prepare'
            with self.assertRaises(ValueError):
                app.prepare(self.args)

    @patch.object(app, 'probe', return_value=None)
    def test_debian_cloud_mirror_list(self, probe):
        sources = {
            'debian.sources': 'Types: deb\nURIs: mirror+file:///etc/apt/mirrors/debian.list\n\n'
                              'Enabled: no\nURIs: https://disabled.example',
            'debian.list': '# https://disabled.example\nhttps://deb.debian.org/debian\n'
        }
        with patch.object(Path, 'glob', side_effect=[[], [Path('debian.sources')]]), \
                patch.object(Path, 'is_symlink', return_value=False), \
                patch.object(app, 'read_status', side_effect=lambda p: sources.get(p.name, '')):
            app.apt_status()
        self.assertIn('deb.debian.org', self.output.getvalue())
        self.assertNotIn('disabled.example', self.output.getvalue())

    @patch.object(app, 'probe', return_value=None)
    @patch.object(app, 'unavailable_ports', return_value=[])
    def test_diagnostics_omit_apt_credentials(self, ports, probe):
        source = 'deb [trusted=yes] https://user:secret@repo.example/token stable main'
        with patch.object(app, 'read_status', side_effect=lambda p: source if p.name == 'sources.list' else ''):
            app.report(['ss'])
        result = self.output.getvalue()
        self.assertIn('repo.example', result)
        self.assertIn('警告', result)
        for text in ['user', 'secret', 'token']:
            self.assertNotIn(text, result)
        self.assertIn('未知', result)
        self.run_command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
