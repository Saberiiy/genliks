"""Test the public render command in temporary directories, without root or a live VPS."""
import base64
import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.parse import parse_qs, unquote, urlsplit
import uuid


SCRIPT = Path(__file__).resolve().parents[1] / 'genlinks.sh'
TYPES = ('vless', 'hysteria2', 'ss', 'trojan')
TARGET = 'site.example'
DOMAIN = 'test.example'


def render(host, dest, *args):
    return subprocess.run(['bash', SCRIPT, 'render', host, dest, *args],
                          capture_output=True, text=True, timeout=15)


class RenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_rejects_invalid_input(self):
        for host, protocols in [('https://test.example', 'ss'), ('test.example:443', 'ss'),
                                ('127.0.0.1', 'ss'), ('::1', 'ss'), ('10.1.2.3', 'ss'),
                                (DOMAIN, 'vmess'), (DOMAIN, 'ss2022,ss'), (DOMAIN, ''), (DOMAIN, 'unknown')]:
            with self.subTest(host=host, protocols=protocols):
                dest = self.root / 'bad'
                self.assertNotEqual(render(host, dest, '--protocols', protocols).returncode, 0)
                self.assertFalse(dest.exists())

    def test_target_required_and_separate(self):
        for extra in [[], ['--reality-server', DOMAIN], ['--reality-server', '8.8.8.8'],
                      ['--protocols', 'ss2022', '--reality-server', TARGET]]:
            self.assertNotEqual(render(DOMAIN, self.root / 'bad', *extra).returncode, 0)
            self.assertFalse((self.root / 'bad').exists())

    def test_private_files_and_no_overwrite(self):
        dest = self.root / 'demo'
        result = render(DOMAIN, dest, '--reality-server', TARGET)
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in [dest, *dest.rglob('*')]:
            self.assertEqual(path.stat().st_mode & 0o777, 0o700 if path.is_dir() else 0o600)
        keys = json.loads((dest / 'settings.json').read_text())['keys']
        self.assertEqual(list(keys), ['vless', 'hysteria2'])
        self.assertEqual(len(set(keys.values())), 2)
        for key in keys.values():
            self.assertNotIn(key, result.stdout + result.stderr)
        before = {p: p.read_bytes() for p in dest.rglob('*') if p.is_file()}
        self.assertNotEqual(render(DOMAIN, dest, '--reality-server', TARGET).returncode, 0)
        self.assertEqual(before, {p: p.read_bytes() for p in dest.rglob('*') if p.is_file()})

    def test_every_protocol_selection(self):
        for host in (DOMAIN, '93.184.216.34'):
            for size in range(1, len(TYPES) + 1):
                for group in itertools.combinations(TYPES, size):
                    with self.subTest(host=host, group=group):
                        self.check_export(host, group)

    def check_export(self, host, group):
        dest = self.root / (host + '-' + '-'.join(group))
        extra = ['--reality-server', TARGET] if 'vless' in group else []
        requested = ['ss2022' if p == 'ss' else p for p in group]
        result = render(host, dest, '--protocols', ','.join(requested), *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        server = json.loads((dest / 'server.json').read_text())
        clients = dest / 'clients'
        raw = (clients / 'links.txt').read_bytes()
        payload = (clients / 'subscription.b64').read_text().strip()
        self.assertEqual(base64.b64decode(payload, validate=True), raw)
        links = raw.decode().splitlines()
        # The renderer writes one JSON flow mapping per YAML list entry.
        profile = clients / 'mihomo.yaml'
        entries = [json.loads(line[4:]) for line in profile.read_text().splitlines()
                   if line.startswith('  - {')]
        proxies, selector = entries[:-1], entries[-1]
        self.assertEqual(selector['proxies'], [p['name'] for p in proxies])
        self.assertEqual(len(set(selector['proxies'])), len(group))
        self.assertEqual(tuple(p['type'] for p in proxies), group)
        self.assertEqual(tuple(i['tag'] for i in server['inbounds']), group)
        self.assertEqual(len(links), len(group))
        if not set(group).intersection({'trojan', 'hysteria2'}):
            self.assertNotIn('certificate_providers', server)
        else:
            provider, = server['certificate_providers']
            self.assertEqual(provider['domain'], [host])
            self.assertEqual(provider['default_server_name'], host)
            self.assertTrue(provider['disable_tls_alpn_challenge'])
        for inbound, node, link in zip(server['inbounds'], proxies, links):
            kind = node['type']
            port = inbound['listen_port']
            self.assertEqual((node['server'], node['port'], node['udp']), (host, port, True))
            self.assertNotIn('skip-cert-verify', node)
            self.assertTrue(link.startswith(kind + '://'))
            uri = urlsplit(link)
            self.assertEqual((uri.scheme, uri.hostname, uri.port, unquote(uri.fragment)),
                             (kind, host, port, node['name']))
            query = parse_qs(uri.query, keep_blank_values=True)
            if kind == 'ss':
                key = inbound['password']
                self.assertEqual(len(base64.b64decode(key, validate=True)), 32)
                self.assertEqual(inbound['method'], '2022-blake3-aes-256-gcm')
                self.assertEqual((uri.username, unquote(uri.password)), (inbound['method'], key))
                self.assertEqual((node['cipher'], node['password']), (inbound['method'], key))
                continue
            tls = inbound['tls']
            self.assertTrue(tls['enabled'])
            if kind == 'vless':
                self.assertNotIn('certificate_provider', tls)
                user, = inbound['users']
                self.assertEqual(uuid.UUID(user['uuid']).version, 4)
                self.assertEqual(uri.username, user['uuid'])
                self.assertEqual(node['uuid'], user['uuid'])
                self.assertEqual(user['flow'], 'xtls-rprx-vision')
                self.assertEqual(node['flow'], user['flow'])
                self.assertEqual(node['servername'], TARGET)
                self.assertEqual(node['network'], 'tcp')
                self.assertTrue(node['tls'])
                self.assertEqual(tls['server_name'], TARGET)
                self.assertEqual(tls['reality']['handshake'], {'server': TARGET, 'server_port': 443})
                sid, = tls['reality']['short_id']
                self.assertRegex(sid, '^[a-f0-9]{16}$')
                self.assertEqual(node['reality-opts']['short-id'], sid)
                public = node['reality-opts']['public-key']
                self.assertEqual(len(base64.urlsafe_b64decode(public + '=')), 32)
                self.assertEqual(query, {'encryption': ['none'], 'security': ['reality'],
                                         'type': ['tcp'], 'flow': [user['flow']], 'sni': [TARGET],
                                         'fp': [node['client-fingerprint']], 'pbk': [public], 'sid': [sid]})
                for f in clients.iterdir():
                    self.assertNotIn(tls['reality']['private_key'], f.read_text())
            else:
                self.assertEqual(tls['certificate_provider'], provider['tag'])
                self.assertEqual(tls['server_name'], host)
                key = inbound['users'][0]['password']
                self.assertEqual(unquote(uri.username), key)
                self.assertEqual(node['password'], key)
                expected = {}
                if host == DOMAIN:
                    self.assertEqual(node['sni'], host)
                    expected['sni'] = [host]
                else:
                    self.assertNotIn('sni', node)
                if kind == 'trojan':
                    expected.update(security=['tls'], type=['tcp'])
                self.assertEqual(query, expected)
                if kind == 'hysteria2':
                    self.assertEqual(uri.path, '/')
                    if not expected:
                        self.assertNotIn('?', link)
                    self.assertEqual(inbound['masquerade']['type'], 'string')
                    self.assertEqual(inbound['masquerade']['status_code'], 200)

        if os.environ.get('TEST_CORES') == '1':
            for cmd in (['sing-box', '-c', dest / 'server.json', 'check'],
                        ['mihomo', '-d', dest, '-f', profile, '-t']):
                check = subprocess.run(cmd, cwd=dest, capture_output=True, text=True, timeout=20)
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == '__main__':
    unittest.main()
