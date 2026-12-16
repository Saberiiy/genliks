"""Exercise host checks and maintenance without touching the host network or package manager."""
import contextlib
import io
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'genlinks.sh'
source = SCRIPT.read_text().split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
app = types.ModuleType('genlinks')
exec(compile(source, str(SCRIPT), 'exec'), app.__dict__)


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(self.output))
        directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for key in ('CONGESTION', 'AVAILABLE', 'BBR_CONF', 'REBOOT', 'CA_BUNDLE'):
            self.stack.enter_context(patch.object(app, key, directory / key))
        app.CA_BUNDLE.write_text('test')
        app.CONGESTION.write_text('cubic\n')
        app.AVAILABLE.write_text('reno cubic bbr\n')
        self.run_command = self.stack.enter_context(patch.object(app.subprocess, 'run'))
        self.sync = self.stack.enter_context(patch.object(app, 'time_sync_status', return_value='未知'))
        self.tty = self.stack.enter_context(patch.object(app.sys.stdin, 'isatty', return_value=False))
        self.args = types.SimpleNamespace(action='install', update=False, bbr=False, protocols=['ss'])

    def test_check_runs_without_starting_maintenance(self):
        with patch.object(app.sys, 'argv', ['genlinks.sh', 'check', '--protocols', 'ss']), \
                patch.object(app, 'report', return_value=['8388/tcp']) as report, \
                patch.object(app, 'manage') as manage:
            app.main()
        report.assert_called_once_with(['ss'])
        manage.assert_not_called()

    def test_maintenance_flags_do_not_apply_to_read_only_actions(self):
        for action in ('check', 'export', 'render'):
            for option in ('--update', '--bbr'):
                with self.subTest(action=action, option=option):
                    args = ['genlinks.sh', action, option]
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

    def test_preserve_legacy_bbr_without_creating_a_second_file(self):
        old = app.BBR_CONF.with_name('99-genliks-bbr.conf')
        original = '# Managed by genliks\nnet.ipv4.tcp_congestion_control = bbr\n'
        old.write_text(original)
        app.enable_bbr()
        self.assertEqual(old.read_text(), original)
        self.assertFalse(app.BBR_CONF.exists())
        self.assertEqual(app.CONGESTION.read_text(), 'bbr\n')
        app.BBR_CONF.write_text(app.BBR_CONTENT)
        with self.assertRaisesRegex(ValueError, '同时存在'):
            app.enable_bbr()
        self.assertEqual(old.read_text(), original)
        self.assertEqual(app.BBR_CONF.read_text(), app.BBR_CONTENT)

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
        report.assert_called_once_with(None)
        self.run_command.assert_not_called()
        self.assertFalse(app.BBR_CONF.exists())
        self.assertIn('本次已跳过', self.output.getvalue())
        self.assertIn('未启用（当前 cubic）', self.output.getvalue())

    def test_summary_refreshes_status_after_upgrade_and_bbr(self):
        self.args.update = self.args.bbr = True
        self.sync.side_effect = ['未同步', '已同步']
        with patch.object(app, 'probe', return_value=None), \
                patch.object(app, 'system_version', side_effect=['old release', 'new release']), \
                patch.object(app, 'update_system', side_effect=app.REBOOT.touch):
            self.assertTrue(app.prepare(self.args))
        before, after = self.output.getvalue().split('系统准备状态汇总')
        self.assertIn('未同步', before)
        self.assertIn('old release', before)
        self.assertIn('new release', after)
        for label, value in [('系统更新', '✓ 已完成'), ('TCP BBR', '✓ 已启用'),
                             ('OpenSSL', '✓ 已安装'), ('根证书', '✓ 已就绪'),
                             ('时间同步', '✓ 已同步'), ('需要重启', '是')]:
            self.assertRegex(after, label + r' +' + value)
        self.assertIn('建议先重启', after)

    @patch.object(app, 'report')
    def test_standalone_summary_does_not_install_missing_tools(self, report):
        self.args.action = 'prepare'
        app.CONGESTION.write_text('bbr\n')
        app.CA_BUNDLE.unlink()
        with patch.object(app.shutil, 'which', return_value=None):
            self.assertTrue(app.prepare(self.args))
        summary = self.output.getvalue().split('系统准备状态汇总')[1]
        self.assertIn('✓ 已启用', summary)
        self.assertIn('缺失或为空', summary)
        self.assertIn('未找到', summary)
        self.assertRegex(summary, r'时间同步 +未知')
        self.assertIn('未检测到重启标记', summary)
        self.run_command.assert_not_called()

    @patch.object(app, 'report', return_value=[])
    def test_prompt_defaults_and_reboot_pause(self, report):
        self.tty.return_value = True
        with patch('builtins.input', side_effect=['', '']):
            self.assertTrue(app.prepare(self.args))
        self.run_command.assert_not_called()
        self.assertFalse(app.BBR_CONF.exists())
        app.REBOOT.touch()
        with patch('builtins.input', side_effect=['n', 'y', '']):
            self.assertFalse(app.prepare(self.args))
        self.assertIn('已暂停', self.output.getvalue())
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
        with patch('builtins.input', return_value='y'):
            self.assertTrue(app.prepare(self.args))
        self.assertNotIn('-y', self.run_command.call_args.args[0])

    @patch.object(app, 'report', return_value=[])
    def test_apt_failure_stops_before_bbr_or_deployment(self, report):
        self.args.update = self.args.bbr = True
        self.run_command.side_effect = subprocess.CalledProcessError(100, 'apt-get')
        with self.assertRaises(subprocess.CalledProcessError):
            app.prepare(self.args)
        self.assertEqual(self.run_command.call_count, 1)
        self.assertFalse(app.BBR_CONF.exists())
        self.assertNotIn('系统准备状态汇总', self.output.getvalue())

    @patch.object(app, 'probe', return_value=None)
    @patch.object(app, 'unavailable_ports', return_value=['8388/tcp'])
    def test_no_node_ports_during_system_preparation(self, ports, probe):
        self.args.bbr = True
        self.assertTrue(app.prepare(self.args))
        ports.assert_not_called()
        self.assertNotIn('端口检查', self.output.getvalue())
        self.assertTrue(app.BBR_CONF.exists())

    def test_dependencies_refreshed_once_and_checked_after_install(self):
        for refreshed in (False, True):
            with self.subTest(refreshed=refreshed):
                app.CA_BUNDLE.unlink()
                self.run_command.reset_mock()

                def install(command, **kwargs):
                    if 'install' in command:
                        app.CA_BUNDLE.write_text('installed')

                self.run_command.side_effect = install
                with patch.object(app.shutil, 'which', side_effect=[None, '/usr/bin/openssl']):
                    app.ensure_dependencies(refreshed)
                self.assertEqual(self.run_command.call_count, 1 if refreshed else 2)
                self.assertEqual(self.run_command.call_args.args[0][-2:], ['ca-certificates', 'openssl'])
        with patch.object(app.shutil, 'which', return_value=None), self.assertRaisesRegex(ValueError, 'openssl'):
            app.ensure_dependencies(True)

    @patch.object(app, 'report', return_value=[])
    def test_bbr_failure_reported_when_optional(self, report):
        self.args.bbr = True
        app.AVAILABLE.write_text('cubic')
        with patch.object(app, 'probe', return_value=None):
            self.assertTrue(app.prepare(self.args))
            self.assertIn('BBR 设置失败', self.output.getvalue())
            self.assertIn('未启用（当前 cubic），本次设置失败', self.output.getvalue())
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


class InstallationFlowTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.tty = self.stack.enter_context(patch.object(app.sys.stdin, 'isatty', return_value=True))
        self.stack.enter_context(patch.object(app, 'probe', return_value=None))
        directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(app, 'REBOOT', directory / 'REBOOT'))
        for attr, name in [('CURRENT', 'genlinks'), ('LEGACY', 'genliks')]:
            self.stack.enter_context(patch.object(app, attr, app.Installation(name, directory)))
        self.stack.enter_context(patch.object(app.pwd, 'getpwnam', side_effect=KeyError))
        self.stack.enter_context(patch.object(app.grp, 'getgrnam', side_effect=KeyError))
        self.stack.enter_context(patch.object(app, 'control')).return_value.stdout = 'not-found'
        self.args = types.SimpleNamespace(action='install', host=None, protocols=None, reality_server=None,
                                          update=False, bbr=False, archive=None)
        self.events = []
        for name in ('report', 'update_system', 'enable_bbr', 'ensure_dependencies', 'check_target',
                     'new_settings', 'binary'):
            self.stack.enter_context(patch.object(app, name,
                                     side_effect=lambda *args, event=name: self.events.append(event)))
        self.ports = self.stack.enter_context(patch.object(app, 'unavailable_ports', return_value=[]))

    def test_upgrade_before_node_prompts_then_check_before_confirmation(self):
        answers = iter(['y', 'y', 'node.example', '', 'site.example', 'n'])

        def answer(prompt):
            self.events.append(prompt.split('（')[0].split(' [')[0].split(' >')[0])
            return next(answers)

        with patch('builtins.input', side_effect=answer):
            self.assertFalse(app.create_installation(self.args))
        self.assertEqual(self.events, [
            'report', '是否更新系统软件包？可能重启部分服务', 'update_system',
            '是否为全机新 TCP 连接启用并持久化 BBR？', 'enable_bbr', 'ensure_dependencies',
            '请输入节点域名或公网 IPv4', '输入编号', '请输入有权使用的其他 TLS 1.3 + HTTP/2 站点域名',
            'check_target', '是否继续安装节点？'])
        self.ports.assert_called_once_with(['vless', 'hysteria2'])
        output = self.output.getvalue()
        self.assertLess(output.index('系统准备状态汇总'), output.index('第 1 步'))
        self.assertFalse(app.CURRENT.root.exists())

    def test_bad_input_and_busy_port_retry_only_node_step(self):
        self.ports.side_effect = [['443/tcp'], []]
        answers = ['n', 'n', '--update', 'y', 'node.example', '5', 'site.example', 'y',
                   'node.example', '7', 'n']
        with patch('builtins.input', side_effect=answers):
            self.assertFalse(app.create_installation(self.args))
        self.assertEqual(self.events, ['report', 'ensure_dependencies', 'check_target'])
        self.assertEqual(self.args.protocols, ['ss'])
        self.assertIsNone(self.args.reality_server)
        self.assertIn('443/tcp', self.output.getvalue())

    def test_empty_host_stops_after_preparation(self):
        with patch('builtins.input', side_effect=['n', 'n', '']):
            self.assertFalse(app.create_installation(self.args))
        self.ports.assert_not_called()
        self.assertEqual(self.events, ['report', 'ensure_dependencies'])

    def test_reboot_prompt_precedes_host(self):
        def upgrade():
            app.REBOOT.touch()
        with patch.object(app, 'update_system', side_effect=upgrade), \
                patch('builtins.input', side_effect=['y', 'n', '']):
            self.assertFalse(app.create_installation(self.args))
        self.ports.assert_not_called()
        self.assertNotIn('第 1 步', self.output.getvalue())
        self.assertIn('已暂停', self.output.getvalue())

    def test_noninteractive_missing_parameters_do_not_upgrade(self):
        self.tty.return_value = False
        self.args.update = True
        for host in (None, 'node.example'):
            self.args.host = host
            with self.assertRaises(ValueError):
                app.create_installation(self.args)
        self.assertFalse(self.events)

    def test_port_taken_during_confirmation_prevents_key_generation(self):
        self.ports.side_effect = [[], ['8388/udp']]
        with patch('builtins.input', side_effect=['n', 'n', 'node.example', '7', 'y']), \
                self.assertRaisesRegex(ValueError, '8388/udp'):
            app.create_installation(self.args)
        self.assertNotIn('new_settings', self.events)


if __name__ == '__main__':
    unittest.main()
