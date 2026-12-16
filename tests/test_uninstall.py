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

SCRIPT = Path(__file__).resolve().parents[1] / 'genlinks.sh'
source = SCRIPT.read_text().split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
app = types.ModuleType('genlinks')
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
        self.inst = app.Installation('genliks', self.base)
        self.inst.unit.parent.mkdir(parents=True)
        self.stack.enter_context(patch.object(app, 'BBR_CONF', self.base / 'BBR_CONF'))
        self.control = self.stack.enter_context(patch.object(app, 'control', side_effect=self.systemd))
        self.ask = self.stack.enter_context(patch('builtins.input', return_value='DELETE'))
        self.private = self.inst.root / 'private'
        (self.private / 'clients').mkdir(parents=True)
        (self.private / 'clients/links.txt').write_text('sample')
        (self.private / 'server.json').write_text('{}')
        (self.private / 'settings.json').write_text(json.dumps({
            'version': app.VERSION, 'host': 'node.example', 'keys': {'vmess': 'old-id'}}))
        (self.inst.root / 'sing-box').touch()
        self.inst.unit.write_text(self.inst.service)
        app.BBR_CONF.write_text('preserve')
        (self.inst.private_state / 'acme').mkdir(parents=True)
        self.inst.state.symlink_to(self.inst.private_state, target_is_directory=True)
        self.external = self.base / 'another-service'
        self.external.mkdir()
        (self.external / 'keep').touch()

    def systemd(self, *args):
        result = ''
        if args[0] == 'show':
            result = {'--property=FragmentPath': str(self.inst.unit),
                      '--property=DropInPaths': '', '--property=ActiveState': 'inactive'}[args[1]]
        return subprocess.CompletedProcess(args, 0, result + '\n')

    def test_old_installation_cleanup_and_rerun(self):
        app.uninstall(self.inst, False)
        self.control.assert_any_call('disable', '--now', self.inst.unit.name)
        self.control.assert_any_call('daemon-reload')
        for path in (self.inst.root, self.inst.unit, self.inst.state, self.inst.private_state):
            self.assertFalse(app.os.path.lexists(path))
        self.assertEqual(app.BBR_CONF.read_text(), 'preserve')
        self.assertTrue((self.external / 'keep').exists())
        app.uninstall(self.inst, False)
        self.ask.assert_called_once()

    def test_dry_run_cancel_and_no_terminal(self):
        app.uninstall(self.inst, True)
        self.ask.assert_not_called()
        self.ask.return_value = 'yes'
        app.uninstall(self.inst, False)
        with patch.object(app.sys.stdin, 'isatty', return_value=False), self.assertRaises(ValueError):
            app.uninstall(self.inst, False)
        self.assertTrue(self.inst.root.exists())
        self.assertTrue(all(c.args[0] == 'show' for c in self.control.call_args_list))

    def test_stop_failure_keeps_files(self):
        def fail(*args):
            if args[0] == 'disable':
                raise subprocess.CalledProcessError(1, 'systemctl')
            return self.systemd(*args)
        self.control.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            app.uninstall(self.inst, False)
        self.assertTrue(self.inst.root.exists() and self.inst.state.exists() and self.inst.unit.exists())

    def test_foreign_unit_or_data_are_never_removed(self):
        self.inst.unit.write_text('different unit')
        with self.assertRaises(ValueError):
            app.uninstall(self.inst, False)
        self.inst.unit.write_text(self.inst.service)
        (self.private / 'not-ours').touch()
        with self.assertRaises(ValueError):
            app.uninstall(self.inst, False)
        self.ask.assert_not_called()

    def test_rejects_redirected_state_or_client_directory(self):
        self.inst.state.unlink()
        self.inst.state.symlink_to(self.external)
        with self.assertRaises(ValueError):
            app.uninstall(self.inst, False)
        self.inst.state.unlink()
        (self.private / 'clients').rename(self.base / 'old')
        (self.private / 'clients').symlink_to(self.external)
        with self.assertRaises(ValueError):
            app.uninstall(self.inst, False)
        self.assertTrue((self.external / 'keep').exists())
        self.ask.assert_not_called()


if __name__ == '__main__':
    unittest.main()
