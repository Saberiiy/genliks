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


SCRIPT = Path(__file__).resolve().parents[1] / 'genliks.sh'
TYPES = ('vless', 'trojan', 'hysteria2', 'vmess', 'ss')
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
                                (DOMAIN, 'vmess,vmess'), (DOMAIN, ''), (DOMAIN, 'unknown')]:
            with self.subTest(host=host, protocols=protocols):
                dest = self.root / 'bad'
                self.assertNotEqual(render(host, dest, '--protocols', protocols).returncode, 0)
                self.assertFalse(dest.exists())

    def test_private_files_and_no_overwrite(self):
        dest = self.root / 'demo'
        result = render(DOMAIN, dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in [dest, *dest.rglob('*')]:
            self.assertEqual(path.stat().st_mode & 0o777, 0o700 if path.is_dir() else 0o600)
        keys = json.loads((dest / 'settings.json').read_text())['keys']
        self.assertEqual(len(set(keys.values())), len(TYPES))
        for key in keys.values():
            self.assertNotIn(key, result.stdout + result.stderr)
        before = {p: p.read_bytes() for p in dest.rglob('*') if p.is_file()}
        self.assertNotEqual(render(DOMAIN, dest).returncode, 0)
        self.assertEqual(before, {p: p.read_bytes() for p in dest.rglob('*') if p.is_file()})

    def test_every_protocol_selection(self):
        for host in (DOMAIN, '93.184.216.34'):
            for size in range(1, len(TYPES) + 1):
                for group in itertools.combinations(TYPES, size):
                    with self.subTest(host=host, group=group):
                        self.check_export(host, group)

    def check_export(self, host, group):
        dest = self.root / (host + '-' + '-'.join(group))
        result = render(host, dest, '--protocols', ','.join(group))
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
        if group == ('ss',):
            self.assertNotIn('certificate_providers', server)
        else:
            provider, = server['certificate_providers']
            self.assertEqual(provider['domain'], [host])
            self.assertTrue(provider['disable_tls_alpn_challenge'])
        for inbound, node, link in zip(server['inbounds'], proxies, links):
            kind = node['type']
            port = inbound['listen_port']
            self.assertEqual((node['server'], node['port'], node['udp']), (host, port, True))
            self.assertNotIn('skip-cert-verify', node)
            self.assertTrue(link.startswith(kind + '://'))
            if kind == 'ss':
                key = inbound['password']
                self.assertEqual(node['cipher'], inbound['method'])
                self.assertEqual(node['password'], key)
            else:
                self.assertTrue(inbound['tls']['enabled'])
                self.assertEqual(inbound['tls']['certificate_provider'], provider['tag'])
                field = 'uuid' if kind in ('vless', 'vmess') else 'password'
                key = inbound['users'][0][field]
                self.assertEqual(node[field], key)
                if field == 'uuid':
                    self.assertEqual(uuid.UUID(key).version, 4)
                    self.assertTrue(node['tls'])
                    self.assertEqual(node['servername'], host)
                else:
                    self.assertEqual(node['sni'], host)
            if kind == 'vmess':
                vmess = json.loads(base64.b64decode(link[8:], validate=True))
                self.assertEqual((vmess['id'], vmess['add'], int(vmess['port']), vmess['ps']),
                                 (key, host, port, node['name']))
                self.assertEqual((vmess['tls'], vmess['sni']), ('tls', host))
                continue
            uri = urlsplit(link)
            self.assertEqual((uri.hostname, uri.port, unquote(uri.fragment)), (host, port, node['name']))
            if kind == 'ss':
                auth = base64.urlsafe_b64decode(uri.username + '===').decode()
                self.assertEqual(auth, inbound['method'] + ':' + key)
            else:
                self.assertEqual(unquote(uri.username), key)
                self.assertEqual(parse_qs(uri.query)['sni'], [host])

        if os.environ.get('TEST_CORES') == '1':
            for cmd in (['sing-box', '-c', dest / 'server.json', 'check'],
                        ['mihomo', '-d', dest, '-f', profile, '-t']):
                check = subprocess.run(cmd, cwd=dest, capture_output=True, text=True, timeout=20)
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == '__main__':
    unittest.main()
