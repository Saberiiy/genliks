"""Deletion tests use only a temporary directory and a simulated systemd."""
import contextlib
import io
import json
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


class ProtocolTests(unittest.TestCase):
    def test_protocol_menu_and_ports(self):
        expected = ['vless,hysteria2', 'vless,hysteria2,ss', 'vless,hysteria2,trojan',
                    'vless,hysteria2,ss,trojan', 'vless', 'hysteria2', 'ss', 'trojan']
        with contextlib.redirect_stdout(io.StringIO()):
            for i, group in enumerate(expected):
                with patch('builtins.input', return_value=str(i + 1)):
                    self.assertEqual(app.menu(), group)
            with patch('builtins.input', side_effect=['bad', '']):
                self.assertEqual(app.menu(), expected[0])
            with patch('builtins.input', return_value='0'), self.assertRaises(SystemExit):
                app.menu()
        self.assertEqual(list(app.endpoints(['vless'])), [(443, 'tcp')])
        self.assertEqual(list(app.endpoints(['ss'])), [(8388, 'tcp'), (8388, 'udp')])
        self.assertEqual(list(app.endpoints(app.selection(app.DEFAULT))),
                         [(80, 'tcp'), (443, 'tcp'), (443, 'udp')])

    def test_key_generation_is_fresh_and_not_deterministic(self):
        a, b = [app.new_settings('node.example', list(app.PORTS), 'site.example') for _ in range(2)]
        self.assertFalse(set(a['keys'].values()) & set(b['keys'].values()))
        self.assertNotEqual(a['reality']['private_key'], b['reality']['private_key'])
        self.assertNotEqual(a['reality']['short_id'], b['reality']['short_id'])

    def test_target_checks_prevent_loop_or_local_address(self):
        for target in ('93.184.216.34', '127.0.0.1', '10.0.0.1'):
            with patch.object(app.socket, 'getaddrinfo',
                              side_effect=[[(0, 0, 0, '', (ip, 443))]
                                           for ip in ('93.184.216.34', target)]), \
                    patch.object(app.socket, 'create_connection') as connect:
                with self.assertRaises(ValueError):
                    app.check_target('node.example', 'site.example')
                connect.assert_not_called()

    def test_target_requires_trusted_tls13_with_h2(self):
        answers = {'node.example': '93.184.216.33', 'site.example': '93.184.216.34'}

        def resolve(host, port, **kwargs):
            return [(0, 0, 0, '', (answers[host], port))]

        with patch.object(app.socket, 'getaddrinfo', side_effect=resolve), \
                patch.object(app.socket, 'create_connection'), \
                patch.object(app.ssl, 'create_default_context') as context, \
                contextlib.redirect_stdout(io.StringIO()):
            ctx = context.return_value
            tls = ctx.wrap_socket.return_value.__enter__.return_value
            for negotiated in ('http/1.1', None):
                tls.selected_alpn_protocol.return_value = negotiated
                with self.assertRaisesRegex(ValueError, 'HTTP/2'):
                    app.check_target('node.example', 'site.example')
            tls.selected_alpn_protocol.return_value = 'h2'
            app.check_target('node.example', 'site.example')
            self.assertEqual(ctx.minimum_version, app.ssl.TLSVersion.TLSv1_3)
            self.assertEqual(ctx.wrap_socket.call_args.kwargs['server_hostname'], 'site.example')

    def test_bad_dns_stops_before_connection(self):
        with patch.object(app.socket, 'getaddrinfo', side_effect=app.socket.gaierror), \
                patch.object(app.socket, 'create_connection') as connect:
            with self.assertRaisesRegex(ValueError, 'DNS'):
                app.check_target('node.example', 'site.example')
            connect.assert_not_called()


class UninstallTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.object(app.sys.stdin, 'isatty', return_value=True))
        for name in ('ROOT', 'UNIT', 'STATE', 'PRIVATE_STATE', 'BBR_CONF'):
            self.stack.enter_context(patch.object(app, name, self.base / name))
        self.control = self.stack.enter_context(patch.object(app, 'control', side_effect=self.systemd))
        self.ask = self.stack.enter_context(patch('builtins.input', return_value='DELETE'))
        self.private = app.ROOT / 'private'
        (self.private / 'clients').mkdir(parents=True)
        (self.private / 'clients/links.txt').write_text('sample')
        (self.private / 'server.json').write_text('{}')
        (self.private / 'settings.json').write_text(json.dumps({
            'version': app.VERSION, 'host': 'node.example', 'keys': {'vmess': 'old-id'}}))
        (app.ROOT / 'sing-box').touch()
        app.UNIT.write_text(app.SERVICE)
        app.BBR_CONF.write_text('preserve')
        (app.PRIVATE_STATE / 'acme').mkdir(parents=True)
        app.STATE.symlink_to(app.PRIVATE_STATE, target_is_directory=True)
        self.external = self.base / 'another-service'
        self.external.mkdir()
        (self.external / 'keep').touch()

    def systemd(self, *args):
        result = ''
        if args[0] == 'show':
            result = {'--property=FragmentPath': str(app.UNIT),
                      '--property=DropInPaths': '', '--property=ActiveState': 'inactive'}[args[1]]
        return subprocess.CompletedProcess(args, 0, result + '\n')

    def test_old_installation_cleanup_and_rerun(self):
        app.uninstall(False)
        self.control.assert_any_call('disable', '--now', app.UNIT.name)
        self.control.assert_any_call('daemon-reload')
        for path in (app.ROOT, app.UNIT, app.STATE, app.PRIVATE_STATE):
            self.assertFalse(app.os.path.lexists(path))
        self.assertEqual(app.BBR_CONF.read_text(), 'preserve')
        self.assertTrue((self.external / 'keep').exists())
        app.uninstall(False)
        self.ask.assert_called_once()

    def test_dry_run_cancel_and_no_terminal(self):
        app.uninstall(True)
        self.ask.assert_not_called()
        self.ask.return_value = 'yes'
        app.uninstall(False)
        with patch.object(app.sys.stdin, 'isatty', return_value=False), self.assertRaises(ValueError):
            app.uninstall(False)
        self.assertTrue(app.ROOT.exists())
        self.assertTrue(all(c.args[0] == 'show' for c in self.control.call_args_list))

    def test_stop_failure_keeps_files(self):
        def fail(*args):
            if args[0] == 'disable':
                raise subprocess.CalledProcessError(1, 'systemctl')
            return self.systemd(*args)
        self.control.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            app.uninstall(False)
        self.assertTrue(app.ROOT.exists() and app.STATE.exists() and app.UNIT.exists())

    def test_foreign_unit_or_data_are_never_removed(self):
        app.UNIT.write_text('different unit')
        with self.assertRaises(ValueError):
            app.uninstall(False)
        app.UNIT.write_text(app.SERVICE)
        (self.private / 'not-ours').touch()
        with self.assertRaises(ValueError):
            app.uninstall(False)
        self.ask.assert_not_called()

    def test_rejects_redirected_state_or_client_directory(self):
        app.STATE.unlink()
        app.STATE.symlink_to(self.external)
        with self.assertRaises(ValueError):
            app.uninstall(False)
        app.STATE.unlink()
        (self.private / 'clients').rename(self.base / 'old')
        (self.private / 'clients').symlink_to(self.external)
        with self.assertRaises(ValueError):
            app.uninstall(False)
        self.assertTrue((self.external / 'keep').exists())
        self.ask.assert_not_called()


if __name__ == '__main__':
    unittest.main()
