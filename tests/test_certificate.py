"""Offline coverage for the IPv4 prompt, certificate cache and ACME renewal report."""
import contextlib
from datetime import datetime, timezone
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
IP = '93.184.216.33'
HOST = 'node.example'


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(self.output))
        self.tty = self.stack.enter_context(patch.object(app.sys.stdin, 'isatty', return_value=True))
        self.stack.enter_context(patch.object(app, 'unavailable_ports', return_value=[]))
        self.target = self.stack.enter_context(patch.object(app, 'check_target'))

    def test_warning_only_for_ip_with_acme(self):
        self.assertFalse(app.warn_ip_certificate(HOST, ['hysteria2', 'trojan']))
        self.assertFalse(app.warn_ip_certificate(IP, ['vless', 'ss']))
        self.assertEqual(self.output.getvalue(), '')
        self.assertTrue(app.warn_ip_certificate(IP, ['vless', 'hysteria2']))
        self.assertTrue(app.warn_ip_certificate(IP, ['trojan']))
        self.assertIn('80/TCP', self.output.getvalue())

    def test_default_decline_retries_before_target_or_deployment(self):
        args = types.SimpleNamespace(host=None, protocols=None, reality_server=None)
        with patch('builtins.input', side_effect=[IP, '', '', HOST, '6']):
            self.assertTrue(app.collect_nodes(args))
        self.assertEqual(args.protocols, ['hysteria2'])
        self.target.assert_called_once_with(HOST, None)

    def test_explicit_yes_and_noninteractive_install(self):
        for interactive in (True, False):
            self.tty.return_value = interactive
            args = types.SimpleNamespace(host=IP, protocols='trojan', reality_server=None)
            with patch('builtins.input', side_effect=['y'] if interactive else []):
                self.assertTrue(app.collect_nodes(args))
        self.assertEqual(self.output.getvalue().count('约 6 天'), 2)


class CertificateCommandTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for attr, name in [('CURRENT', 'genlinks'), ('LEGACY', 'genliks')]:
            stack.enter_context(patch.object(app, attr, app.Installation(name, root)))
        app.CURRENT.root.mkdir(parents=True)
        app.CURRENT.unit.parent.mkdir(parents=True)
        stack.enter_context(patch.object(app.os, 'geteuid', return_value=0))
        stack.enter_context(patch.object(app, 'probe', return_value=None))
        self.report = stack.enter_context(patch.object(app, 'report'))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.warning = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        app.CURRENT.unit.write_text(app.CURRENT.service)
        self.settings = app.new_settings(HOST, ['trojan'])
        self.private = app.CURRENT.root / 'private'
        app.stage(self.private, self.settings)

    def command(self, action):
        with patch.object(app.sys, 'argv', ['genlinks.sh', action]):
            app.main()

    def assert_skipped(self, reason, error=ValueError):
        self.command('check')
        self.report.assert_called_once()
        self.assertIn('证书检查跳过', self.warning.getvalue())
        self.assertIn(reason, self.warning.getvalue())
        self.assertNotIn(self.settings['keys']['trojan'], self.warning.getvalue())
        with self.assertRaises(error):
            self.command('cert')

    def test_old_installation(self):
        (self.private / 'settings.json').write_text(json.dumps(dict(self.settings, schema=1)))
        self.assert_skipped('旧版节点')

    def test_first_certificate_not_yet_issued(self):
        self.assert_skipped('未找到当前节点的 ACME 证书')

    def test_modified_server_config(self):
        (self.private / 'server.json').write_text('{}')
        self.assert_skipped('服务端配置已被修改')

    def test_missing_file(self):
        (self.private / 'settings.json').unlink()
        self.assert_skipped('settings.json', FileNotFoundError)

    def test_incomplete_settings(self):
        (self.private / 'settings.json').write_text('{}')
        self.assert_skipped('节点配置', KeyError)

    def test_truncated_settings(self):
        (self.private / 'settings.json').write_text('{"host":')
        self.assert_skipped('节点配置', json.JSONDecodeError)

    def test_openssl_timeout(self):
        timeout = subprocess.TimeoutExpired(['openssl', 'x509'], 5)
        with patch.object(app, 'inspect_certificate', side_effect=timeout):
            self.assert_skipped('openssl', subprocess.TimeoutExpired)

    def test_environment_report_errors_still_propagate(self):
        self.report.side_effect = OSError('environment report failed')
        with self.assertRaisesRegex(OSError, 'environment report failed'):
            self.command('check')
        self.assertEqual(self.warning.getvalue(), '')

    def test_certificate_status_only_sets_exit_code_for_cert(self):
        for code in (0, 1, 2):
            with self.subTest(code=code), patch.object(app, 'check_certificate', return_value=code) as check:
                self.command('check')
                check.assert_called_once_with()
                with self.assertRaises(SystemExit) as result:
                    self.command('cert')
                self.assertEqual(result.exception.code, code)
        self.assertEqual(self.warning.getvalue(), '')


class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.inst = app.Installation('genlinks', root)
        self.inst.state.parent.mkdir(parents=True)
        self.inst.state.symlink_to(self.inst.private_state)
        self.directory = self.inst.private_state / 'acme/certificates/acme-v02.api.letsencrypt.org-directory'
        self.crt = self.directory / HOST / (HOST + '.crt')
        self.crt.parent.mkdir(parents=True)
        self.meta = self.crt.with_suffix('.json')
        ca = root / 'ca.pem'
        self.stack.enter_context(patch.object(app, 'CA_BUNDLE', ca))

        def openssl(*args):
            subprocess.run(['openssl', *args], check=True, capture_output=True, timeout=8, cwd=root)

        key = ['-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes']
        openssl('req', '-x509', *key, '-subj', '/CN=QA issuer', '-days', '30',
                '-keyout', 'ca.key', '-out', ca)
        openssl('req', '-new', *key, '-subj', '/CN=QA intermediate', '-keyout', 'issuer.key', '-out', 'issuer.csr')
        (root / 'ca-ext').write_text('basicConstraints=critical,CA:TRUE,pathlen:0\n'
                                     'subjectKeyIdentifier=hash\nkeyUsage=critical,keyCertSign,cRLSign\n')
        openssl('x509', '-req', '-in', 'issuer.csr', '-CA', ca, '-CAkey', 'ca.key', '-set_serial', '17',
                '-days', '12', '-extfile', 'ca-ext', '-out', 'issuer.pem')
        openssl('req', '-new', *key, '-subj', '/CN=' + HOST, '-keyout', 'node.key', '-out', 'node.csr')
        (root / 'extensions').write_text(f'subjectAltName=DNS:{HOST},IP:{IP}\nauthorityKeyIdentifier=keyid\n')
        openssl('x509', '-req', '-in', 'node.csr', '-CA', 'issuer.pem', '-CAkey', 'issuer.key',
                '-set_serial', '128', '-days', '6', '-extfile', 'extensions', '-out', self.crt)
        self.leaf = self.crt.read_bytes()
        self.crt.write_bytes(self.leaf + (root / 'issuer.pem').read_bytes())

    def test_missing_intermediate_is_not_trusted(self):
        self.crt.write_bytes(self.leaf)
        self.assertIn('验证失败', app.inspect_certificate(self.inst, HOST).problem)

    def test_domain_ip_and_wrong_address(self):
        for host in (HOST, IP, 'other.example', '93.184.216.34'):
            if host != HOST:
                (self.directory / host).mkdir()
                (self.directory / host / (host + '.crt')).write_bytes(self.crt.read_bytes())
            cert = app.inspect_certificate(self.inst, host)
            self.assertEqual(not cert.problem, host in (HOST, IP))
            self.assertEqual(cert.end - cert.start, 6 * 86400)

    def test_missing_damaged_or_linked_cache_fails_closed(self):
        saved = self.crt.read_bytes()
        self.crt.unlink()
        with self.assertRaisesRegex(ValueError, '未找到'):
            app.inspect_certificate(self.inst, HOST)
        self.crt.write_text('bad PEM')
        with self.assertRaisesRegex(ValueError, '解析'):
            app.inspect_certificate(self.inst, HOST)
        self.crt.unlink()
        self.meta.write_bytes(saved)
        self.crt.symlink_to(self.meta)
        with self.assertRaises(OSError):
            app.inspect_certificate(self.inst, HOST)

    def test_renewal_schedule_matches_leaf_and_is_not_reported_as_success(self):
        cert = app.inspect_certificate(self.inst, HOST)
        self.assertTrue(cert.identifier.endswith('.AIA'))  # DER serial 0x00 0x80
        scheduled = cert.start + 4 * 86400
        date = datetime.fromtimestamp(scheduled, timezone.utc).isoformat()
        info = {'_uniqueIdentifier': cert.identifier, '_selectedTime': date}
        self.meta.write_text(json.dumps({'issuer_data': {'renewal_info': info}}))
        self.assertEqual(app.renewal_time(self.inst, HOST, cert), scheduled)
        with patch.object(app.time, 'time', return_value=scheduled - 3600):
            self.assertEqual(app.certificate_report(self.inst, HOST, cert, True), 0)
        with patch.object(app.time, 'time', return_value=scheduled + 1):
            self.assertEqual(app.certificate_report(self.inst, HOST, cert, True), 2)
        self.assertIn(app.utc(scheduled), self.output.getvalue())
        self.assertIn('已到计划时间', self.output.getvalue())
        self.assertNotIn('续期成功', self.output.getvalue())
        info['_uniqueIdentifier'] = 'previous.certificate'
        self.meta.write_text(json.dumps({'issuer_data': {'renewal_info': info}}))
        self.assertIsNone(app.renewal_time(self.inst, HOST, cert))

    def test_bad_or_absent_metadata_is_not_a_failure(self):
        cert = app.inspect_certificate(self.inst, HOST)
        self.assertIsNone(app.renewal_time(self.inst, HOST, cert))
        self.meta.write_text('invalid data')
        self.assertEqual(app.certificate_report(self.inst, HOST, cert, True), 0)
        self.assertIn('未查到', self.output.getvalue())
        self.assertNotIn('invalid data', self.output.getvalue())

    def test_malformed_schedule_never_exposes_metadata(self):
        cert = app.inspect_certificate(self.inst, HOST)
        for timestamp in ('untrusted text', '2099-01-01T00:00:00Z', None):
            info = {'_uniqueIdentifier': cert.identifier, '_selectedTime': timestamp}
            self.meta.write_text(json.dumps({'issuer_data': {'renewal_info': info}}))
            self.assertIsNone(app.renewal_time(self.inst, HOST, cert))
        self.assertNotIn('untrusted text', self.output.getvalue())

    def test_expired_not_yet_valid_soon_and_stopped(self):
        cert = app.inspect_certificate(self.inst, HOST)
        for now, message in [(cert.start - 1, '尚未生效'), (cert.end, '已过期')]:
            with patch.object(app.time, 'time', return_value=now):
                current = app.inspect_certificate(self.inst, HOST)
                self.assertIn(message, current.problem)
                self.assertEqual(app.certificate_report(self.inst, HOST, current, True), 1)
        with patch.object(app.time, 'time', return_value=cert.end - 3660):
            self.assertEqual(app.certificate_report(self.inst, HOST, cert, True), 2)
        self.assertIn('0 天 1 小时 1 分钟', self.output.getvalue())
        self.assertEqual(app.certificate_report(self.inst, HOST, cert, False), 1)
        self.assertIn('自动续期可能中断', self.output.getvalue())

    def test_non_acme_command_skips_cache_and_service(self):
        settings = {'host': IP, 'keys': {'ss': 'unused'}}
        self.inst.root.mkdir(parents=True)
        with patch.object(app, 'detect_installation', return_value=self.inst), patch.object(app.os, 'geteuid', return_value=0), \
                patch.object(app, 'load_managed', return_value=(settings, {})), \
                patch.object(app, 'probe') as probe, patch.object(app, 'inspect_certificate') as inspect:
            self.assertEqual(app.check_certificate(), 0)
        inspect.assert_not_called()
        probe.assert_not_called()
        self.assertIn('无需申请', self.output.getvalue())
