#!/usr/bin/env bash
# Single-file deployment and host checks for Debian/Ubuntu.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if ! command -v python3 >/dev/null; then
  if [[ ${1:-} != install || ${EUID} != 0 || ! -d /run/systemd/system ||
        ( ! -t 0 && ( $# -lt 2 || ${2:-} == -* ) ) || ${2:-} == -h || ${2:-} == --help ]]; then
    echo '需要 Python 3。请先安装 python3。' >&2
    exit 1
  fi
  echo '安装脚本需要 Python 3，先通过当前 APT 软件源安装 python3 和根证书。'
  apt-get -o APT::Update::Error-Mode=any update
  DEBIAN_FRONTEND=noninteractive apt-get install --no-install-recommends -y python3 ca-certificates
fi
umask 077
# Keep stdin available for prompts and APT, including when run via sudo.
exec python3 -I /dev/fd/3 "$@" 3<<'PYTHON'
import argparse
import base64
from contextlib import ExitStack
from datetime import datetime
import errno
import fcntl
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import NamedTuple
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import urlopen
import uuid

VERSION = '1.14.9'
RELEASES = {
    'x86_64': ('amd64', '24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33'),
    'aarch64': ('arm64', '4b5430e10694163a03abe0781213a4e1d9120394c21b65edcd6337d1b3a0d505'),
}
DEFAULT = 'vless,hysteria2'
PORTS = {'vless': 443, 'hysteria2': 443, 'ss': 8388, 'trojan': 8443}
TCP = Path('/proc/sys/net/ipv4')
CONGESTION = TCP / 'tcp_congestion_control'
AVAILABLE = TCP / 'tcp_available_congestion_control'
BBR_CONF = Path('/etc/sysctl.d/99-genlinks-bbr.conf')
BBR_CONTENT = '# Managed by genlinks\nnet.ipv4.tcp_congestion_control = bbr\n'
REBOOT = Path('/run/reboot-required')
SYSTEMD_RUNTIME = Path('/run/systemd/system')
CA_BUNDLE = Path('/etc/ssl/certs/ca-certificates.crt')
SERVICE_TEMPLATE = """[Unit]
Description={title} sing-box
Wants=network-online.target
After=network-online.target

[Service]
DynamicUser=yes
User={name}
StateDirectory={name}
StateDirectoryMode=0700
WorkingDirectory=/var/lib/{name}
LoadCredential=server.json:/opt/{name}/private/server.json
ExecStart=/opt/{name}/sing-box --disable-color -c %d/server.json run
Restart=on-failure
RestartSec=10s
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
AmbientCapabilities=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
"""


class Installation:
    """All paths and the exact systemd unit for one deployment name."""
    def __init__(self, name, prefix=Path('/')):
        self.name = name
        self.root = prefix / 'opt' / name
        self.unit = prefix / 'etc/systemd/system' / (name + '.service')
        self.state = prefix / 'var/lib' / name
        self.private_state = prefix / 'var/lib/private' / name
        self.lock = prefix / 'run' / (name + '.lock')
        self.service = SERVICE_TEMPLATE.format(name=name, title=name.capitalize())

    def present(self):
        # Count partial installs and dangling symlinks too. Never install over them.
        return any(os.path.lexists(p) for p in (self.root, self.unit, self.state, self.private_state))


CURRENT = Installation('genlinks')
LEGACY = Installation('genliks')


def detect_installation():
    if LEGACY.present():
        require(not CURRENT.present(), '同时发现 genlinks 和 genliks 安装痕迹，请先核对两个实例，未执行变更。')
        return LEGACY
    return CURRENT


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def normalize(value):
    host = value.lower().rstrip('.')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split('.')
        require(len(host) <= 253 and len(labels) > 1 and not labels[-1].isdigit()
                and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', x) for x in labels),
                '请填写完整域名或公网 IPv4，勿附加协议、路径或端口。')
    else:
        require(ip.version == 4 and ip.is_global and not ip.is_multicast, '此原型仅接受公网 IPv4 或域名。')
    return host


def selection(value):
    items = ['ss' if name in ('ss2022', 'ss-2022') else name for name in value.split(',')]
    require(set(items) <= set(PORTS) and len(items) == len(set(items)), '协议无效或重复。')
    return [p for p in PORTS if p in items]


def menu():
    choices = [
        (DEFAULT, 'VLESS Reality + Hysteria2（默认）'),
        (DEFAULT + ',ss', '默认组合 + SS-2022'),
        (DEFAULT + ',trojan', '默认组合 + Trojan'),
        (DEFAULT + ',ss,trojan', '默认组合 + SS-2022 + Trojan'),
        ('vless', '仅 VLESS Reality'),
        ('hysteria2', '仅 Hysteria2'),
        ('ss', '仅 SS-2022'),
        ('trojan', '仅 Trojan'),
    ]
    print('选择节点组合（VLESS 使用 TCP + Vision + REALITY）')
    for i, (_, title) in enumerate(choices, 1):
        print(f'  {i}. {title}')
    while True:
        choice = input('输入编号 [1]，按 0 取消 > ').strip() or '1'
        if choice == '0':
            sys.exit('已取消。')
        if choice in [str(i) for i in range(1, len(choices) + 1)]:
            return choices[int(choice) - 1][0]
        print('请选择菜单中的编号。')


def reality_server(host, name):
    require(name, 'VLESS 需要 --reality-server，填写你有权使用的另一 HTTPS 站点域名。')
    target = normalize(name)
    require(not target.split('.')[-1].isdigit() and target != host,
            'REALITY 握手站点必须使用独立的域名，不能填本机节点地址。')
    return target


def configure_protocols(args):
    if args.protocols is None and sys.stdin.isatty():
        args.protocols = menu()
    args.protocols = selection(DEFAULT if args.protocols is None else args.protocols)
    if warn_ip_certificate(args.host, args.protocols) and sys.stdin.isatty():
        if not confirm('是否继续使用短期 IP 证书？按回车重新填写节点信息'):
            return False
    if 'vless' in args.protocols:
        if args.reality_server is None and sys.stdin.isatty():
            args.reality_server = input('请输入有权使用的其他 TLS 1.3 + HTTP/2 站点域名 > ').strip()
        args.reality_server = reality_server(args.host, args.reality_server)
    else:
        require(args.reality_server is None, '仅 VLESS 使用 --reality-server。')
    return True


def check_target(host, target):
    # Avoid a loop back to the public VLESS listener. Only check the configured HTTPS endpoint.
    def addresses(name):
        try:
            return {item[4][0] for item in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
        except socket.gaierror as exc:
            raise ValueError(f'{name} 解析失败，请检查 DNS 记录。') from exc

    nodes = addresses(host)
    require(len(nodes) == 1, '要求一个直连公网 A 记录，暂不处理多地址或 AAAA。')
    print('节点公网 IPv4', normalize(next(iter(nodes))))
    if target:
        ips = addresses(target)
        require(ips and nodes.isdisjoint(ips) and all(ipaddress.ip_address(i).is_global for i in ips),
                '握手站点必须解析到不同于节点的公网地址。')
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.set_alpn_protocols(['h2', 'http/1.1'])
        try:
            with socket.create_connection((target, 443), timeout=6) as sock:
                with ctx.wrap_socket(sock, server_hostname=target) as tls:
                    require(tls.selected_alpn_protocol() == 'h2', '握手站点未协商出 HTTP/2（h2）。')
                    print('握手站点验证通过', target, tls.version(), 'HTTP/2')
        except OSError as exc:
            raise ValueError('握手站点无法完成受信的 TLS 1.3 连接，请检查站点、证书和系统时间。') from exc


def collect_nodes(args):
    print('── 第 1 步 · 节点信息与连通性检查 ──', flush=True)
    while True:
        try:
            if args.host is None:
                args.host = input('请输入节点域名或公网 IPv4（回车取消）> ').strip()
                if not args.host:
                    print('已取消安装，已完成的系统操作保留。')
                    return False
            args.host = normalize(args.host)
            if not configure_protocols(args):
                args.host = args.protocols = args.reality_server = None
                continue
            show_ports(args.protocols)
            busy = unavailable_ports(args.protocols)
            require(not busy, '端口不可用，请检查占用：' + '、'.join(busy))
            check_target(args.host, args.reality_server)
            return True
        except ValueError as exc:
            if not sys.stdin.isatty():
                raise
            print('节点检查失败：', exc)
            if not confirm('是否重新填写节点信息？', default=True):
                print('已取消安装，已完成的系统操作保留。')
                return False
            args.host = args.protocols = args.reality_server = None


def new_settings(host, protocols, target=None):
    keys = {}
    for p in protocols:
        if p == 'ss':
            keys[p] = base64.b64encode(secrets.token_bytes(32)).decode()
        elif p == 'vless':
            keys[p] = str(uuid.uuid4())
        else:
            keys[p] = secrets.token_urlsafe(24)
    settings = {'schema': 2, 'version': VERSION, 'host': host, 'keys': keys}
    if 'vless' in protocols:
        settings['reality'] = {
            'server': reality_server(host, target),
            'private_key': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='),
            'short_id': secrets.token_hex(8)}
    return settings


def public_key(private):
    # RFC 8410 PKCS#8 / SubjectPublicKeyInfo for X25519. No private keys on the command line.
    require(shutil.which('openssl'), '生成 Reality 公钥需要系统的 openssl 命令。')
    require(re.fullmatch(r'[A-Za-z0-9_-]{43}', private), 'Reality 私钥格式无效。')
    der = bytes.fromhex('302e020100300506032b656e04220420') + base64.urlsafe_b64decode(private + '=')
    result = subprocess.run(['openssl', 'pkey', '-inform', 'DER', '-pubout', '-outform', 'DER'],
                            input=der, stdout=subprocess.PIPE, check=True, timeout=10).stdout
    require(len(result) == 44 and result.startswith(bytes.fromhex('302a300506032b656e032100')),
            '无法从 X25519 私钥导出公钥。')
    return base64.urlsafe_b64encode(result[-32:]).decode().rstrip('=')


def reality_node(ib, client, address, key, host, reality):
    name = reality_server(host, reality['server'])
    sid = reality['short_id']
    require(re.fullmatch(r'[0-9a-f]{16}', sid), 'Reality short ID 无效。')
    public = public_key(reality['private_key'])
    flow = 'xtls-rprx-vision'
    ib['users'] = [{'uuid': key, 'flow': flow}]
    ib['tls'] = {'enabled': True, 'server_name': name, 'reality': {
        'enabled': True, 'handshake': {'server': name, 'server_port': 443},
        'private_key': reality['private_key'], 'short_id': [sid]}}
    client.update(uuid=key, network='tcp', tls=True, servername=name, flow=flow)
    client['client-fingerprint'] = 'chrome'
    client['reality-opts'] = {'public-key': public, 'short-id': sid}
    return f'vless://{key}@{address}?' + urlencode({
        'encryption': 'none', 'security': 'reality', 'type': 'tcp', 'flow': flow,
        'sni': name, 'fp': 'chrome', 'pbk': public, 'sid': sid})


def needs_certificate(protocols):
    return bool(set(protocols) & {'hysteria2', 'trojan'})


def is_ipv4(host):
    try:
        ipaddress.IPv4Address(host)
        return True
    except ValueError:
        return False


def warn_ip_certificate(host, protocols):
    if not needs_certificate(protocols) or not is_ipv4(host):
        return False
    print('注意：使用公网 IPv4 部署 Hysteria2 或 Trojan 时，sing-box 将向 Let’s Encrypt '
          '申请短期 IP 证书（约 6 天）。请保持服务运行且 80/TCP 公网可达以便自动续期，建议优先使用域名。',
          file=sys.stderr, flush=True)
    return True


def build(settings):
    """Only the profiles generated here are exportable. A custom inbound is never guessed."""
    host, keys = settings['host'], settings['keys']
    require(settings.get('schema') == 2, '检测到旧版节点。重建请先使用 uninstall，现有节点未修改。')
    require(settings['version'] == VERSION and normalize(host) == host
            and list(keys) == selection(','.join(keys)), '已保存的设置不属于当前版本。')
    server = {
        'log': {'level': 'warn'},
        'dns': {'servers': [{'type': 'local', 'tag': 'local'}]},
        'inbounds': [], 'outbounds': [{'type': 'direct', 'tag': 'out'}],
        'route': {'default_domain_resolver': 'local', 'rules': [
            {'action': 'resolve'},
            {'ip_is_private': True, 'action': 'reject'},
            {'ip_cidr': ['0.0.0.0/8', '100.64.0.0/10', '169.254.0.0/16', '224.0.0.0/4',
                         'fe80::/10', 'ff00::/8'], 'action': 'reject'}], 'final': 'out'}
    }
    if needs_certificate(keys):
        server['certificate_providers'] = [{
            'type': 'acme', 'tag': 'shared', 'domain': [host], 'default_server_name': host,
            'provider': 'letsencrypt', 'data_directory': 'acme', 'disable_tls_alpn_challenge': True}]
    proxies, links = [], []
    for p, key in keys.items():
        port = PORTS[p]
        label = {'vless': 'vless-reality', 'ss': 'ss2022'}.get(p, p)
        name = f'{host}-{label}-{port}'
        address = f'{host}:{port}'
        ib = {'type': 'shadowsocks' if p == 'ss' else p, 'tag': p, 'listen': '0.0.0.0', 'listen_port': port}
        client = {'name': name, 'type': p, 'server': host, 'port': port, 'udp': True}
        if p == 'vless':
            link = reality_node(ib, client, address, key, host, settings['reality'])
        elif p == 'ss':
            method = '2022-blake3-aes-256-gcm'
            ib.update(method=method, password=key)
            client.update(cipher=method, password=key)
            require(len(base64.b64decode(key, validate=True)) == 32, 'SS-2022 密钥长度错误。')
            link = f'ss://{method}:{quote(key, safe="")}@{address}'
        else:
            ib['tls'] = {'enabled': True, 'server_name': host, 'certificate_provider': 'shared'}
            ib['users'] = [{'password': key}]
            # IP certificates use the server address for verification, without a DNS SNI.
            opts = {} if is_ipv4(host) else {'sni': host}
            client.update(password=key, **opts)
            if p == 'trojan':
                opts.update(security='tls', type='tcp')
            else:
                ib['masquerade'] = {'type': 'string', 'status_code': 200,
                                    'headers': {'Content-Type': 'text/html; charset=utf-8'},
                                    'content': '<!doctype html><title>Online</title><p>Online</p>'}
            suffix = '/' if p == 'hysteria2' else ''
            link = f'{p}://{quote(key, safe="")}@{address}{suffix}'
            if opts:
                link += '?' + urlencode(opts)
        link += '#' + quote(name, safe='')
        server['inbounds'].append(ib)
        proxies.append(client)
        links.append(link)
    names = [p['name'] for p in proxies]
    group = {'name': 'PROXY', 'type': 'select', 'proxies': names}
    # JSON flow mappings inside YAML keep arbitrary strings quoted.
    yaml = 'proxies:\n' + ''.join('  - ' + json.dumps(p) + '\n' for p in proxies)
    yaml += 'proxy-groups:\n  - ' + json.dumps(group) + '\nrules:\n  - "MATCH,PROXY"\n'
    raw = '\n'.join(links) + '\n'
    return server, {'links.txt': raw, 'subscription.b64': base64.b64encode(raw.encode()).decode() + '\n', 'mihomo.yaml': yaml}


def write_file(path, text):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as f:
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def stage(directory, settings):
    directory.mkdir(mode=0o700)
    server, files = build(settings)
    for name, doc in [('settings.json', settings), ('server.json', server)]:
        write_file(directory / name, json.dumps(doc, indent=2) + '\n')
    return files


def export_files(directory, files):
    dest = directory / 'clients'
    dest.mkdir(exist_ok=True, mode=0o700)
    require(not dest.is_symlink(), 'clients 目录不能是符号链接。')
    for name, data in files.items():
        write_file(dest / name, data)
    print('客户端文件（含密钥，请通过 SSH/SFTP 取回）', dest.resolve())
    print('links.txt  subscription.b64  mihomo.yaml')


def endpoints(protocols):
    if needs_certificate(protocols):
        yield 80, 'tcp'
    for p in protocols:
        if p != 'hysteria2':
            yield PORTS[p], 'tcp'
        if p in ('ss', 'hysteria2'):
            yield PORTS[p], 'udp'


def show_ports(protocols, check=False):
    label = '检查端口' if check else '需要直达 VPS 的端口'
    print(label, ', '.join(f'{p}/{n}' for p, n in endpoints(protocols)), flush=True)


def port_free(port, proto):
    try:
        with socket.socket(type=socket.SOCK_STREAM if proto == 'tcp' else socket.SOCK_DGRAM) as sock:
            sock.bind(('0.0.0.0', port))
        return True
    except OSError:
        return False


def unavailable_ports(protocols):
    return [f'{p}/{net}' for p, net in endpoints(protocols) if not port_free(p, net)]


def read_status(path):
    try:
        return path.read_text(errors='replace').strip()
    except OSError:
        return ''


def probe(*cmd):
    """Report unknown on a missing tool, insufficient privilege or timeout."""
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, errors='replace',
                              env={**os.environ, 'LC_ALL': 'C'}, check=True, timeout=12).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def apt_status():
    # Only display host names. Source URLs can contain login credentials or tokens.
    hosts = set()
    insecure = False
    directory = Path('/etc/apt/sources.list.d')
    for path in [Path('/etc/apt/sources.list'), *directory.glob('*.list'), *directory.glob('*.sources')]:
        data = read_status(path)
        for section in (re.split(r'\n\s*\n', data) if path.suffix == '.sources' else data.splitlines()):
            section = re.sub(r'(?m)#.*$', '', section)
            if re.search(r'(?im)^Enabled:\s*no\s*$', section):
                continue
            if re.search(r'(?i)\b(trusted|allow-insecure)\s*[:=]\s*yes\b', section):
                insecure = True
            # Debian cloud images commonly keep their HTTP mirrors in separate lists.
            for name in re.findall(r'mirror\+file:/+etc/apt/mirrors/([\w.-]+\.list)(?=\s|$)', section):
                mirror = Path('/etc/apt/mirrors') / name
                if not mirror.is_symlink():
                    section += '\n' + re.sub(r'(?m)#.*$', '', read_status(mirror))
            for url in re.findall(r'https?://[^\s]+', section):
                try:
                    host = urlsplit(url).hostname
                except ValueError:
                    continue
                if host and re.fullmatch(r'[a-z0-9.:_-]+', host):
                    hosts.add(host)
    print('APT 软件源主机', ', '.join(sorted(hosts)) or '未识别', '（请自行核对来源）')
    if insecure:
        print('警告：发现强制信任或允许不安全来源的设置，请先检查 APT 配置。')
    result = probe('apt-get', '-s', '-o', 'Dir::Cache::pkgcache=', '-o', 'Dir::Cache::srcpkgcache=',
                   '--with-new-pkgs', 'upgrade')
    if result is None or not any(Path('/var/lib/apt/lists').glob('*_Packages*')):
        print('系统更新：本地软件包索引不可用，待刷新后确认。')
    else:
        packages = [line for line in result.splitlines() if line.startswith('Inst ')]
        security = sum('security' in line.partition('(')[2].lower() for line in packages)
        print(f'系统更新：本地索引预计安装或升级 {len(packages)} 个包，含 security 标记 {security} 个（索引可能过期）。')


def firewall_status():
    states = []
    ufw = probe('ufw', 'status')
    if ufw:
        states.append('UFW ' + ufw.splitlines()[0])
    if probe('firewall-cmd', '--state') == 'running':
        states.append('firewalld 运行中')
    if probe('nft', 'list', 'tables'):
        states.append('存在 nftables 表')
    rules = probe('iptables', '-S')
    if rules and re.search(r'^(-A |-P \S+ (DROP|REJECT))', rules, re.M):
        states.append('存在 iptables 规则')
    return '，'.join(states) or '未确认本机规则，请核对主机防火墙和云安全组'


def system_version():
    release = re.search(r'^PRETTY_NAME=(.+)$', read_status(Path('/etc/os-release')), re.M)
    return release[1].strip('"') if release else platform.system()


def time_sync_status():
    sync = probe('timedatectl', 'show', '-p', 'NTPSynchronized', '--value')
    return {'yes': '已同步', 'no': '未同步'}.get(sync, '未知')


def report(protocols=None):
    print('── VPS 环境检查 ──')
    print('系统', system_version(), platform.machine(), platform.release())
    apt_status()
    print('时间同步', time_sync_status())
    print('防火墙', firewall_status())
    ssh = dict(re.findall(r'^(\w+) (\S+)', probe('sshd', '-T') or '', re.M))
    print('SSH 全局配置（连接匹配规则可能不同）', '密码', ssh.get('passwordauthentication', '未知'),
          '公钥', ssh.get('pubkeyauthentication', '未知'), 'root', ssh.get('permitrootlogin', '未知'))
    current = read_status(CONGESTION)
    available = read_status(AVAILABLE).split()
    print('TCP 拥塞控制', current or '未知', '· BBR',
          '已启用' if current == 'bbr' else '可用' if 'bbr' in available else '未加载或内核不支持')
    if protocols is not None:
        for inst in (CURRENT, LEGACY):
            if probe('systemctl', 'is-active', inst.unit.name) == 'active':
                print(f'{inst.name} 服务运行中，正在使用的节点端口会显示为占用。')
        busy = unavailable_ports(protocols)
        print('端口检查', '、'.join(busy) + ' 已占用或无权绑定' if busy else '所选端口均可绑定')
    if REBOOT.exists():
        print('系统提示需要重启，请安排维护时间。')
    print('检查仅供参考，无法验证镜像可信度或公网可达性。', flush=True)


def apt(*args, unattended=False):
    env = os.environ.copy()
    if unattended:
        env['DEBIAN_FRONTEND'] = 'noninteractive'
    subprocess.run(['apt-get', *args], check=True, env=env, umask=0o022)


def update_system():
    print('刷新软件源并升级系统包。软件包安装期间可能会重启服务。', flush=True)
    apt('-o', 'APT::Update::Error-Mode=any', 'update')
    options = ['--with-new-pkgs', '--no-remove']
    unattended = not sys.stdin.isatty()
    if unattended:
        options.extend(['-y', '-o', 'Dpkg::Options::=--force-confold'])
    apt(*options, 'upgrade', unattended=unattended)
    print('系统软件包升级命令已完成。此操作不会更新独立安装的 sing-box。')


def missing_dependencies():
    packages = []
    if not CA_BUNDLE.is_file() or not CA_BUNDLE.stat().st_size:
        packages.append('ca-certificates')
    if not shutil.which('openssl'):
        packages.append('openssl')
    return packages


def ensure_dependencies(index_updated):
    packages = missing_dependencies()
    if packages:
        print('正在补齐部署依赖', ', '.join(packages), flush=True)
        if not index_updated:
            apt('-o', 'APT::Update::Error-Mode=any', 'update')
        apt('install', '--no-install-recommends', '--no-remove', '-y', *packages, unattended=True)
        remaining = missing_dependencies()
        require(not remaining, '部署依赖仍不可用，请检查：' + '、'.join(remaining))


def enable_bbr():
    # Preserve the administrator's qdisc and unrelated sysctls.
    conf, content = BBR_CONF, BBR_CONTENT
    old = conf.with_name('99-genliks-bbr.conf')
    if os.path.lexists(old):
        require(not os.path.lexists(conf), '同时存在新旧 BBR 配置，请先核对，未修改。')
        conf, content = old, BBR_CONTENT.replace('genlinks', 'genliks')
    previous = CONGESTION.read_text().strip()
    managed = os.path.lexists(conf)
    if managed:
        require(not conf.is_symlink() and conf.is_file() and conf.read_text() == content,
                f'{conf} 已存在且内容不同，拒绝覆盖。')
    if 'bbr' not in AVAILABLE.read_text().split():
        require(probe('modprobe', 'tcp_bbr') is not None and 'bbr' in AVAILABLE.read_text().split(),
                '当前内核无法加载 tcp_bbr，可能缺少模块或受虚拟化限制。')
    created = False
    try:
        if previous != 'bbr':
            CONGESTION.write_text('bbr\n')
        require(CONGESTION.read_text().strip() == 'bbr', '内核未接受 BBR 设置。')
        if not managed:
            with conf.open('x') as f:
                created = True
                f.write(content)
                f.flush()
                os.fchmod(f.fileno(), 0o644)
                os.fsync(f.fileno())
    except BaseException:
        if created:
            conf.unlink(missing_ok=True)
        if previous != 'bbr' and read_status(CONGESTION) == 'bbr':
            CONGESTION.write_text(previous + '\n')
        raise
    print(f'BBR 已启用，原 TCP 算法为 {previous}。开机配置保存在 {conf}。')


def confirm(question, default=False):
    while True:
        answer = input(question + (' [Y/n] ' if default else ' [y/N] ')).strip().lower()
        if not answer:
            return default
        if answer in ('y', 'yes', '是', 'n', 'no', '否'):
            return answer in ('y', 'yes', '是')
        print('请输入 y 或 n。')


def preparation_summary(updated, bbr_failed, reboot):
    current = read_status(CONGESTION)
    if current == 'bbr':
        bbr = '已启用' if bbr_failed else '✓ 已启用'
    else:
        bbr = f'未启用（当前 {current}）' if current else '未知'
    if bbr_failed:
        bbr += '，本次设置失败'
    missing = missing_dependencies()
    sync = time_sync_status()
    print('\n──────── 系统准备状态汇总 ────────')
    print('系统版本    ', system_version())
    print('系统更新    ', '✓ 已完成' if updated else '本次已跳过')
    print('TCP BBR     ', bbr)
    print('OpenSSL     ', '未找到' if 'openssl' in missing else '✓ 已安装')
    print('根证书      ', '缺失或为空' if 'ca-certificates' in missing else '✓ 已就绪')
    print('时间同步    ', '✓ 已同步' if sync == '已同步' else sync)
    print('需要重启    ', '是' if reboot else '未检测到重启标记')
    print('──────────────────────────────────\n', flush=True)


def prepare(args):
    installing = args.action == 'install'
    if installing:
        print('── 第 0 步 · 系统准备 ──', flush=True)
    report(None if installing else args.protocols)
    interactive = sys.stdin.isatty() and not (args.update or args.bbr)
    update = args.update or (interactive and confirm('是否更新系统软件包？可能重启部分服务'))
    if update:
        update_system()
    bbr = args.bbr or (interactive and confirm('是否为全机新 TCP 连接启用并持久化 BBR？'))
    bbr_failed = False
    if bbr:
        try:
            enable_bbr()
        except (ValueError, OSError) as exc:
            if not installing:
                raise
            bbr_failed = True
            print(f'警告：BBR 设置失败，继续安装节点。{exc}', file=sys.stderr)
    if installing:
        ensure_dependencies(update)
    reboot = REBOOT.exists()
    preparation_summary(update, bbr_failed, reboot)
    if installing and reboot:
        print('系统提示需要重启。建议先重启 VPS，再继续建节点。脚本不会自动重启。', flush=True)
        if sys.stdin.isatty() and not confirm('是否暂不重启，直接继续安装？'):
            print('已暂停，请手动重启后重新运行安装命令。')
            return False
    elif update and reboot:
        print('系统提示需要重启。请自行安排重启，脚本不会重启主机。')
    if not installing and not (update or bbr):
        print('未更改系统。如需执行操作，请添加 --update 或 --bbr。')
    return True


def binary(dest, archive):
    arch, digest = RELEASES[platform.machine()]
    root = f'sing-box-{VERSION}-linux-{arch}'
    url = f'https://github.com/SagerNet/sing-box/releases/download/v{VERSION}/{root}.tar.gz'
    with tempfile.TemporaryFile(dir=dest.parent) as buf:
        sha = hashlib.sha256()
        with (archive.open('rb') if archive else urlopen(url, timeout=60)) as data:
            for chunk in iter(lambda: data.read(1024 * 1024), b''):
                sha.update(chunk)
                buf.write(chunk)
                require(buf.tell() <= 128 * 1024**2, '压缩包超出预期大小。')
        require(sha.hexdigest() == digest, 'sing-box SHA-256 不匹配，未安装。')
        buf.seek(0)
        with tarfile.open(fileobj=buf, mode='r:gz') as tar:
            item = tar.getmember(root + '/sing-box')
            require(item.isfile(), '未找到预期的程序。')
            with tar.extractfile(item) as src, dest.open('xb') as dst:
                shutil.copyfileobj(src, dst)
        dest.chmod(0o755)


def control(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, text=True, stdout=subprocess.PIPE)


def check_config(root):
    private = root / 'private'
    subprocess.run([str(root / 'sing-box'), '-c', str(private / 'server.json'), 'check'],
                   cwd=private, check=True)


def acme_asset(inst, host, extension):
    # CertMagic writes the cache as the service user. Never follow links inside it as root.
    state = inst.state.resolve()
    require(state in (inst.state, inst.private_state) and normalize(host) == host, '证书缓存路径异常。')
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = None
        for name in (state, 'acme', 'certificates', 'acme-v02.api.letsencrypt.org-directory', host):
            parent = os.open(name, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(host + extension, flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as f:
            require(stat.S_ISREG(os.fstat(fd).st_mode), '证书缓存文件类型异常。')
            data = f.read(1024 * 1024 + 1)
            require(len(data) <= 1024 * 1024, '证书缓存文件过大。')
            return data


class Certificate(NamedTuple):
    start: int
    end: int
    identifier: str
    problem: str


def ari_identifier(details):
    # The ACME renewal identifier uses the DER integer, including a possible sign byte.
    aki = re.search(r'Authority Key Identifier:\s*(?:keyid:)?([0-9a-fA-F:]+)', details)
    serial = re.search(r'^serial=([0-9a-fA-F]+)$', details, re.M)
    if not aki or not serial:
        return ''
    try:
        key = bytes.fromhex(aki[1].replace(':', ''))
        number = bytes.fromhex(serial[1])
    except ValueError:
        return ''
    if number[0] & 0x80:
        number = b'\x00' + number
    return '.'.join(base64.urlsafe_b64encode(v).decode().rstrip('=') for v in (key, number))


def renewal_time(inst, host, cert):
    # Optional CertMagic/acmez data. Never attribute a stale schedule to a new leaf.
    if not cert.identifier:
        return None
    try:
        info = json.loads(acme_asset(inst, host, '.json'))['issuer_data']['renewal_info']
        if info['_uniqueIdentifier'] != cert.identifier:
            return None
        selected = datetime.fromisoformat(info['_selectedTime'].replace('Z', '+00:00'))
        if selected.tzinfo and cert.start < selected.timestamp() < cert.end:
            return selected.timestamp()
    except (KeyError, TypeError, AttributeError, ValueError, OSError, OverflowError, RecursionError):
        pass
    return None


def inspect_certificate(inst, host):
    try:
        pem = acme_asset(inst, host, '.crt')
    except FileNotFoundError as exc:
        raise ValueError('未找到当前节点的 ACME 证书缓存。') from exc
    result = subprocess.run(['openssl', 'x509', '-noout', '-dates', '-serial', '-ext',
                             'authorityKeyIdentifier'], input=pem, capture_output=True, timeout=5)
    details = result.stdout.decode('ascii', errors='replace')
    fields = dict(re.findall(r'^not(Before|After)=(.+)$', details, re.M))
    require(not result.returncode and len(fields) == 2, '无法解析当前节点的证书。')
    start, end = (ssl.cert_time_to_seconds(fields[key]) for key in ('Before', 'After'))
    now = time.time()
    problem = ''
    if now < start:
        problem = '尚未生效，请检查系统时间'
    elif now >= end:
        problem = '已过期'
    else:
        # Use the same public PEM snapshot for the leaf and the intermediate chain.
        with tempfile.TemporaryFile() as chain:
            chain.write(pem)
            chain.seek(0)
            verify = subprocess.run(['openssl', 'verify', '-purpose', 'sslserver', '-CAfile',
                                     str(CA_BUNDLE), '-untrusted', f'/dev/fd/{chain.fileno()}',
                                     '-verify_ip' if is_ipv4(host) else '-verify_hostname', host],
                                    input=pem, capture_output=True, pass_fds=(chain.fileno(),), timeout=5)
        if verify.returncode:
            problem = '证书链或节点地址验证失败'
    return Certificate(start, end, ari_identifier(details), problem)


def utc(timestamp):
    return time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(timestamp))


def certificate_report(inst, host, cert, active):
    now = time.time()
    remaining = cert.end - now
    minutes = max(0, int(remaining // 60))
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    plan = renewal_time(inst, host, cert)
    print('── 本机 ACME 证书 ·', host, '──')
    print('证书状态', cert.problem or '有效', '· 到期时间', utc(cert.end))
    print('剩余有效期', f'{days} 天 {hours} 小时 {minutes} 分钟')
    print('自动续期', '由运行中的 sing-box 管理' if active else '未确认服务运行，自动续期可能中断')
    print('计划续期', utc(plan) if plan is not None else '未查到匹配的 ACME 续期计划')
    soon = remaining <= min(7 * 86400, (cert.end - cert.start) / 3)
    overdue = plan is not None and plan <= now
    if overdue:
        print('已到计划时间，缓存中仍为原证书。')
    if soon and not cert.problem:
        print('证书临近到期，请留意续期结果。')
    if cert.problem or not active or soon or overdue:
        print(f'请核对系统时间、80/TCP 公网可达性及 journalctl -u {inst.name} 的续期日志。')
        return 1 if cert.problem or not active else 2
    return 0


def check_certificate():
    require(os.geteuid() == 0, '检查证书需要 root。')
    inst = detect_installation()
    require(inst.root.is_dir(), '未发现本脚本的安装目录。')
    settings, _ = load_managed(inst)
    if not needs_certificate(settings['keys']):
        print('当前协议组合无需申请本机 ACME 证书。')
        return 0
    host = settings['host']
    active = probe('systemctl', 'is-active', inst.unit.name) == 'active'
    return certificate_report(inst, host, inspect_certificate(inst, host), active)


def ready(inst, settings):
    host, protocols = settings['host'], settings['keys']
    context = ssl.create_default_context()
    deadline = time.monotonic() + (150 if needs_certificate(protocols) else 10)
    reason = '服务尚未启动'
    while time.monotonic() < deadline:
        try:
            if control('is-active', '--quiet', inst.unit.name, check=False).returncode:
                raise OSError('systemd 服务未运行')
            for p in protocols:
                if p == 'hysteria2':
                    continue
                with socket.create_connection(('127.0.0.1', PORTS[p]), timeout=3) as sock:
                    if p == 'trojan':
                        with context.wrap_socket(sock, server_hostname=host):
                            pass
            for port, net in endpoints(protocols):
                if net == 'udp':
                    with socket.socket(type=socket.SOCK_DGRAM) as probe:
                        try:
                            probe.bind(('0.0.0.0', port))
                        except OSError as exc:
                            if exc.errno != errno.EADDRINUSE:
                                raise
                        else:
                            raise OSError(f'{port}/udp 尚未监听')
            if needs_certificate(protocols):
                cert = inspect_certificate(inst, host)
                require(not cert.problem, cert.problem)
                return cert
            return None
        except (OSError, ValueError) as exc:
            reason = str(exc)
            time.sleep(2)
    raise RuntimeError(f'本机检查超时（{reason}）。请检查端口、DNS、证书、系统时间和 journalctl -u {inst.name}。')


def load_managed(inst):
    private = inst.root / 'private'
    require(not inst.root.is_symlink() and not private.is_symlink() and not inst.unit.is_symlink()
            and inst.unit.is_file() and inst.unit.read_text() == inst.service, '安装目录或服务与此版本不符，拒绝覆盖。')
    settings = json.loads((private / 'settings.json').read_text())
    expected, files = build(settings)
    require(json.loads((private / 'server.json').read_text()) == expected,
            '服务端配置已被修改，停止操作，以免导出不匹配的节点。')
    return settings, files


def create_installation(args):
    inst = CURRENT
    for candidate in (CURRENT, LEGACY):
        require(not candidate.present(), f'发现 {candidate.name} 文件或状态目录，停止安装。')
        require(control('show', '--property=LoadState', '--value', candidate.unit.name).stdout.strip()
                == 'not-found', f'{candidate.unit.name} 已被使用或无法访问 systemd。')
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(inst.name)
        except KeyError:
            continue
        raise ValueError('系统已有同名用户或组，停止安装。')
    # Reject incomplete automation before performing any package upgrades.
    if not sys.stdin.isatty():
        require(args.host is not None, '非交互安装请提供节点域名或公网 IPv4。')
        protocols = selection(DEFAULT if args.protocols is None else args.protocols)
        if 'vless' in protocols:
            reality_server(args.host, args.reality_server)
        else:
            require(args.reality_server is None, '仅 VLESS 使用 --reality-server。')
    if not prepare(args) or not collect_nodes(args):
        return False
    print('── 第 2 步 · 确认并部署 ──', flush=True)
    print('节点地址', args.host, '· 协议', ', '.join('ss2022' if p == 'ss' else p for p in args.protocols))
    if sys.stdin.isatty() and not confirm('是否继续安装节点？', default=True):
        print('已取消节点安装。已完成的系统操作保留。')
        return False
    # Ports may have been taken while the user reviewed the installation.
    busy = unavailable_ports(args.protocols)
    require(not busy, '安装前端口状态已改变，请检查占用：' + '、'.join(busy))
    if not inst.root.parent.exists():
        inst.root.parent.mkdir()
        inst.root.parent.chmod(0o755)
    with tempfile.TemporaryDirectory(dir=inst.root.parent) as temp:
        root = Path(temp) / 'bundle'
        root.mkdir()
        stage(root / 'private', new_settings(args.host, args.protocols, args.reality_server))
        binary(root / 'sing-box', args.archive)
        check_config(root)
        root.chmod(0o755)
        with inst.unit.open('x') as file:
            try:
                file.write(inst.service)
                file.flush()
                os.fchmod(file.fileno(), 0o644)
                root.rename(inst.root)
            except BaseException:
                inst.unit.unlink()
                raise
    return True


def verify_removal(inst):
    """Accept the exact original unit from either generation, without executing its binary."""
    private = inst.root / 'private'
    require(inst.root.resolve() == inst.root and inst.root.is_dir() and inst.unit.resolve() == inst.unit and inst.unit.is_file()
            and inst.unit.read_text() == inst.service, '服务文件或安装路径不属于本脚本，拒绝删除。')
    require(control('show', '--property=FragmentPath', '--value', inst.unit.name).stdout.strip() == str(inst.unit),
            'systemd 加载的服务路径不同，拒绝删除。')
    require(not control('show', '--property=DropInPaths', '--value', inst.unit.name).stdout.strip(),
            '检测到额外的 systemd 服务配置，拒绝删除。')
    require(not private.is_symlink() and private.is_dir() and not (inst.root / 'sing-box').is_symlink()
            and (inst.root / 'sing-box').is_file(), '安装目录结构与预期不符。')
    for directory, allowed in [(inst.root, {'sing-box', 'private'}),
                               (private, {'server.json', 'settings.json', 'clients'}),
                               (private / 'clients', {'links.txt', 'subscription.b64', 'mihomo.yaml'})]:
        if directory.exists():
            require(directory.is_dir() and all(item.name in allowed and not item.is_symlink()
                    and (item.is_dir() if item.name in ('clients', 'private') else item.is_file())
                    for item in directory.iterdir()), '安装目录中存在未知文件或链接，拒绝删除。')
    settings = json.loads((private / 'settings.json').read_text())
    require(settings.get('version') == VERSION and settings.get('schema', 1) in (1, 2)
            and isinstance(settings.get('keys'), dict) and settings['keys']
            and (private / 'server.json').is_file(), '无法确认节点归属，拒绝删除。')
    if inst.state.is_symlink():
        require(inst.state.resolve() == inst.private_state, '证书状态目录链接异常，拒绝删除。')
    for state in (inst.state, inst.private_state):
        if state.is_symlink() and state == inst.state:
            continue
        require(state.resolve() == state and (not state.exists() or
                (state.is_dir() and all(item.name == 'acme' and not item.is_symlink()
                                        for item in state.iterdir()))),
                '状态目录含其他数据或链接，拒绝删除。')
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        mount = Path(line.split()[4])
        require(not any(mount == p or p in mount.parents for p in (inst.root, inst.state, inst.private_state, inst.unit)),
                '发现独立挂载点，拒绝删除。')
    return len(settings['keys'])


def uninstall(inst, dry_run):
    if not inst.present():
        print('未发现本脚本安装的节点，无需卸载。')
        return
    count = verify_removal(inst)
    print(f'将停止并禁用 {inst.unit.name}，永久删除该实例全部 {count} 个节点、密钥、客户端文件和证书状态。')
    print('删除范围', inst.root, inst.unit, inst.state, inst.private_state)
    print('保留安装脚本、系统软件包、BBR、SSH、防火墙及其他服务。')
    if dry_run:
        print('仅预览，未执行卸载。')
        return
    require(sys.stdin.isatty(), '卸载需在交互终端确认。')
    if input('旧链接将全部失效。输入 DELETE 确认，其他输入取消 > ').strip() != 'DELETE':
        print('已取消，原节点未变更。')
        return
    verify_removal(inst)
    control('disable', '--now', inst.unit.name)
    require(control('show', '--property=ActiveState', '--value', inst.unit.name).stdout.strip()
            in ('inactive', 'failed'), '无法确认服务已停止，保留文件。')
    # DynamicUser normally creates a public symlink and a private state directory.
    if inst.state.is_symlink():
        inst.state.unlink()
    for path in (inst.state, inst.private_state, inst.root):
        if path.exists():
            shutil.rmtree(path)
    inst.unit.unlink()
    control('daemon-reload')
    print(f'本机 {inst.name} 节点已全部卸载。重新安装将生成全新的凭据。')


def manage(args):
    require(os.geteuid() == 0 and SYSTEMD_RUNTIME.is_dir(), '此操作需要 systemd 和 root。')
    require(platform.machine() in RELEASES, '仅支持 x86_64 / aarch64。')
    require(int(control('--version').stdout.split()[1]) >= 249, '需要 systemd 249 或更高版本。')
    with ExitStack() as stack:
        lock = stack.enter_context(CURRENT.lock.open('a'))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Serialize with older management scripts when an old deployment or lock exists.
        if LEGACY.present() or os.path.lexists(LEGACY.lock):
            old_lock = stack.enter_context(LEGACY.lock.open('a'))
            fcntl.flock(old_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inst = detect_installation()
        if inst is LEGACY:
            print(f'检测到原有 {inst.unit.name}，沿用 {inst.root}，不迁移或重建节点。')
        if args.action == 'uninstall':
            uninstall(inst, args.dry_run)
            return
        if args.action == 'prepare':
            prepare(args)
            return
        if args.action == 'install':
            if not inst.present():
                if not create_installation(args):
                    return
            else:
                require(not (args.bbr or args.update), '已有安装，请使用 prepare 单独更新系统或设置 BBR。')
        settings, files = load_managed(inst)
        if args.action == 'install':
            protocols = selection(args.protocols) if isinstance(args.protocols, str) else args.protocols
            require((args.host is None or settings['host'] == args.host)
                    and (protocols is None or list(settings['keys']) == protocols)
                    and (args.reality_server is None or
                         settings.get('reality', {}).get('server') == normalize(args.reality_server)),
                    '参数和已有安装不同，已保留原配置及密钥。全新安装请先使用 uninstall。')
            if args.host is None:
                print('已检测到已有安装，复用原配置和密钥。节点地址', settings['host'])
        check_config(inst.root)
        if args.action == 'install':
            control('daemon-reload')
            active = control('is-active', '--quiet', inst.unit.name, check=False).returncode == 0
            try:
                if not active:
                    control('start', inst.unit.name)
                if needs_certificate(settings['keys']):
                    print('等待本机监听和证书，首次签发最长等待 150 秒。', flush=True)
                cert = ready(inst, settings)
                control('enable', inst.unit.name)
            except BaseException:
                if not active:
                    control('stop', inst.unit.name, check=False)
                print('保留已有凭据及证书状态。排查后可用相同参数重试。', file=sys.stderr)
                raise
        else:
            cert = ready(inst, settings)
        if cert is not None:
            certificate_report(inst, settings['host'], cert, active=True)
        export_files(inst.root / 'private', files)
        print('本机检查完成。仍需从外部网络逐项验证防火墙、UDP 和实际客户端。')


def main():
    parser = argparse.ArgumentParser(prog='bash genlinks.sh', description='只管理本脚本创建的实例。')
    sub = parser.add_subparsers(dest='action', required=True)
    commands = {'check': '只读检查环境、端口及已安装节点的证书', 'prepare': '检查环境，按需更新系统或启用 BBR，不更改节点',
                'render': '离线输出到新目录', 'install': '部署到全新 systemd VPS'}
    for cmd, description in commands.items():
        item = sub.add_parser(cmd, help=description, description=description, allow_abbrev=False)
        if cmd == 'install':
            item.add_argument('host', nargs='?', help='独立域名或公网 IPv4，首次交互安装可在系统准备后填写')
        elif cmd == 'render':
            item.add_argument('host', help='独立域名或公网 IPv4')
        item.add_argument('--protocols', help='vless,hysteria2,ss2022,trojan 中任选，默认 vless,hysteria2')
        if cmd in ('render', 'install'):
            item.add_argument('--reality-server', help='VLESS 的 TLS 1.3 + HTTP/2 握手站点域名（须有使用授权）')
        if cmd in ('prepare', 'install'):
            item.add_argument('--update', action='store_true', help='升级系统软件包，非交互时自动确认')
            item.add_argument('--bbr', action='store_true', help='启用并持久化全机 TCP BBR')
        if cmd == 'render':
            item.add_argument('directory', type=Path)
        if cmd == 'install':
            item.add_argument('--archive', type=Path, help='使用本地官方 tar.gz，仍校验 SHA-256')
    sub.add_parser('export', help='检查已部署的本机服务并重新导出，不换密钥')
    sub.add_parser('cert', help='只读检查节点证书有效期和自动续期状态')
    remove = sub.add_parser('uninstall', help='删除本脚本安装的全部节点及证书，需输入 DELETE', allow_abbrev=False)
    remove.add_argument('--dry-run', action='store_true', help='只列出删除范围')
    args = parser.parse_args()
    if args.action in ('render', 'install') and args.host is not None:
        args.host = normalize(args.host)
    if args.action == 'check' or (args.action == 'prepare' and args.protocols is not None):
        args.protocols = selection(DEFAULT if args.protocols is None else args.protocols)
        show_ports(args.protocols, check=True)
    if args.action == 'check':
        report(args.protocols)
        if os.geteuid() == 0 and (CURRENT.present() or LEGACY.present()):
            try:
                check_certificate()
            except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
                print('证书检查跳过：节点配置不完整或格式有误。', file=sys.stderr)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                print(f'证书检查跳过：{exc}', file=sys.stderr)
    elif args.action == 'cert':
        sys.exit(check_certificate())
    elif args.action == 'render':
        args.protocols = selection(DEFAULT if args.protocols is None else args.protocols)
        if 'vless' not in args.protocols:
            require(args.reality_server is None, '仅 VLESS 使用 --reality-server。')
        warn_ip_certificate(args.host, args.protocols)
        show_ports(args.protocols)
        files = stage(args.directory, new_settings(args.host, args.protocols, args.reality_server))
        export_files(args.directory, files)
        print('仅离线生成，未安装、未申请证书、未启动服务。')
    else:
        manage(args)


if __name__ == '__main__':
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit('操作已中断。请核对已完成的系统操作。')
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError,
            tarfile.TarError) as exc:
        sys.exit(f'操作失败：{exc}')
PYTHON
