# genliks

在一台新的 Debian 或 Ubuntu VPS 上，用一个脚本安装 sing-box、创建节点并导出客户端配置。默认创建 VLESS、Trojan、Hysteria2、VMess 和 Shadowsocks 各一个节点，可以只选其中几种。

| 你的情况 | 使用哪个脚本 |
| --- | --- |
| 查看主机环境，不更新系统 | `sudo bash genliks.sh check` |
| 只更新系统或启用 BBR，保留已有节点 | `sudo bash genliks.sh prepare` |
| 新 VPS，想从零安装 | [genliks.sh](genliks.sh) 的 `install` 命令 |
| 已用本项目安装，想重新导出 | `sudo bash genliks.sh export` |
| 自己维护了 sing-box 配置 | 原有的 [gen-links.sh](gen-links.sh)，仅适合下文列出的基础配置 |

## 下载并运行

在 VPS 的 SSH 终端执行。示例使用 Bash、curl 和 sha256sum，已用 root 登录时去掉 `sudo`。以下下载地址固定到[本版脚本](https://github.com/Saberiiy/genliks/blob/4ce92ec706a66f83bd2fe3340efb4022dd49bfd6/genliks.sh)，请在自己可写的私有目录中操作。下载或校验失败时命令会停止。

### 已有节点，检查或维护系统

复制下面整段，即使你之前下载过旧版也可以使用。新文件另存为 `genliks-prepare.sh`，无需输入域名或重新部署节点。

```bash
curl -fsSL https://raw.githubusercontent.com/Saberiiy/genliks/4ce92ec706a66f83bd2fe3340efb4022dd49bfd6/genliks.sh -o genliks-prepare.sh &&
echo '67ecf6472954c624762b3ffbcf770e6e4accca5b9eb4293c1d236e8eb83ce89d  genliks-prepare.sh' | sha256sum -c - &&
sudo bash ./genliks-prepare.sh prepare
```

### 新 VPS，从零安装

1. 准备 Debian 或 Ubuntu、x86_64 或 arm64、systemd 249 或更高版本和 root 权限。首次安装缺少 Python 3 时，脚本会先通过当前 APT 软件源安装 Python 3 和根证书。仅缺根证书时，会在确认安装后补装。
2. 使用独立域名，仅保留一个指向这台 VPS 公网 IPv4 的 A 记录。确保系统时间正确。暂不支持多地址、AAAA、CDN 代理或公网端口映射。
3. 在云安全组与主机防火墙中放行[所选协议的入站端口](#默认端口)。脚本保留现有防火墙和 SSH 配置。

将 `node.example.com` 换成你的域名。默认安装五种协议，按需安装时请先在最后一行追加 `--protocols` 及协议列表。

```bash
curl -fsSL https://raw.githubusercontent.com/Saberiiy/genliks/4ce92ec706a66f83bd2fe3340efb4022dd49bfd6/genliks.sh -o genliks.sh &&
echo '67ecf6472954c624762b3ffbcf770e6e4accca5b9eb4293c1d236e8eb83ce89d  genliks.sh' | sha256sum -c - &&
sudo bash ./genliks.sh install node.example.com
```

**按需安装**时，使用 `--protocols` 指定逗号分隔的协议列表。以下命令是首次安装的另一种选择。

```bash
sudo bash genliks.sh install node.example.com --protocols vless,trojan,hysteria2
```

**仅使用 SS** 时可以直接填写公网 IPv4，无需证书。下面的变量请先设置为 VPS 的地址。

```bash
sudo bash genliks.sh install "${VPS_IPV4:?请先设置 VPS_IPV4}" --protocols ss
```

## 主机检查、系统更新与 BBR

以下命令按已下载的 `genliks.sh` 举例。若使用上方维护专用的文件名，请把命令中的文件名换成 `genliks-prepare.sh`。检查与维护需要 Python 3。

| 命令 | 作用 |
| --- | --- |
| `sudo bash genliks.sh check` | 只检查本机，不更新软件包、不加载 BBR 模块、不写配置 |
| `sudo bash genliks.sh prepare` | 在终端分别询问是否升级系统包、是否启用 BBR，默认均为否 |
| `sudo bash genliks.sh prepare --bbr` | 只启用并持久化 BBR |
| `sudo bash genliks.sh prepare --update` | 只刷新 APT 索引和升级系统包 |
| `sudo bash genliks.sh prepare --update --bbr` | 先升级系统包，再设置 BBR |

**交互行为**　首次 `install` 与 `prepare` 会显示环境检查。两项维护操作均可按回车跳过。首次安装会在维护之后再确认是否继续部署，默认继续。取消部署会保留已完成的系统操作。已有安装同参重跑直接复用原配置，维护请使用 `prepare`。

**自动化**　首次 `install` 也支持 `--update` 和 `--bbr`。指定任一选项时，只做明确指定的维护操作，跳过脚本提问。没有交互终端时，未指定的维护操作默认跳过。显式指定 `--update` 且标准输入不是终端时，APT 会自动确认并保留本地修改过的配置文件。交互终端中请核对 APT 自己的升级清单。

**检查范围**　脚本显示系统和内核版本、APT 源主机名、基于本地索引的模拟升级结果、时间同步、主机防火墙、SSH 全局配置、端口和当前 TCP 拥塞控制。加 `--protocols ss` 等参数可缩小端口检查范围。已有节点占用对应端口是正常现象。缺少工具或权限时，部分状态会显示未知。索引可能过期，security 标记数量仅供参考。这里无法检查云安全组、证明镜像可信或排除后门。

**系统更新**　先核对软件源并备份重要数据。脚本运行 `apt-get update` 和 `apt-get --with-new-pkgs --no-remove upgrade`，会升级可更新的系统包，可能重启部分服务。APT 失败时停止后续步骤。脚本不会自动重启主机、切换发行版、清理软件包或升级独立安装的 sing-box。若系统生成 `/run/reboot-required`，脚本会提示安排重启。

**BBR**　脚本只使用当前内核，必要时调用 `modprobe tcp_bbr`。它为全机新 TCP 连接设置默认拥塞控制，保留原有队列规则，不直接控制 Hysteria2 的 QUIC/UDP 传输。启用后会读回验证，并写入 `/etc/sysctl.d/99-genliks-bbr.conf`。若已有同名文件内容不同，脚本拒绝覆盖。内核不支持或容器禁止写入时，`prepare` 返回失败，首次 `install` 则给出警告并继续部署。

重启后用 `cat /proc/sys/net/ipv4/tcp_congestion_control` 确认输出为 `bbr`。若被其他系统策略覆盖，请检查本机 sysctl 配置。要恢复原设置，请先确认上述文件由本脚本创建，再将其移出 `/etc/sysctl.d/`，并用 `sudo sysctl -w net.ipv4.tcp_congestion_control=原算法` 恢复启用前记录的算法。

## 默认端口

| 协议参数 | 节点类型 | 允许入站 |
| --- | --- | --- |
| 选择任一 TLS 节点 | Let's Encrypt HTTP-01 验证、续期 | 80/TCP |
| `vless` | VLESS over TCP + TLS | 443/TCP |
| `trojan` | Trojan over TCP + TLS | 8443/TCP |
| `hysteria2` | Hysteria2 | 443/UDP |
| `vmess` | VMess over TCP + TLS，alterId 为 0 | 2087/TCP |
| `ss` | Shadowsocks AES-256-GCM | 8388/TCP 和 8388/UDP |

VLESS 和 Hysteria2 可以同时使用 443，因为两者使用不同的传输协议。启用 TLS 时，脚本配置 sing-box 共享一个 ACME 证书，80/TCP 需持续允许验证请求。域名或 IP 可能出现在公开的证书透明度日志里。脚本也接受 IP 作为 TLS 端点，IP 短期证书的在线签发和客户端兼容性还有待验证。

## 取回和导入配置

服务通过本机检查后，脚本将文件写到 **`/opt/genliks/private/clients/`**。默认目录权限 0700、文件权限 0600。通过可信的 SSH 或 SFTP 会话取回所需文件。普通账号可通过已授权的 sudo 读取指定文件。

| 文件 | 建议用法 |
| --- | --- |
| `links.txt` | 每行一条 URI。在 Shadowrocket（小火箭）或 v2rayN 中先试导入单条链接，按客户端版本尝试批量导入 |
| `subscription.b64` | URI 列表的 Base64 文本，供支持这种格式的客户端读取。脚本不会创建在线订阅网址 |
| `mihomo.yaml` | 用 Clash Verge Rev 等 Mihomo 客户端导入本地配置，在 PROXY 组选择节点。默认所有流量使用所选节点，已有分流规则时请先备份 |

**三个文件都包含认证信息。** Base64 可以直接解码。不要上传到公开仓库、在线转换站或公共文件服务器。不要分发服务端的 `settings.json`、`server.json` 或证书目录。

## 管理和排查

```bash
# 用相同凭据重新导出
sudo bash genliks.sh export

# 查看服务状态和最近日志
sudo systemctl status genliks --no-pager
sudo journalctl -u genliks -n 50 --no-pager

# 如需停用，保留文件并关闭开机启动
sudo systemctl disable --now genliks
```

- 安装会校验 [sing-box 1.14.9 官方压缩包](https://github.com/SagerNet/sing-box/releases/tag/v1.14.9) 的 SHA-256。在无法访问 GitHub 的 VPS 上，可给安装命令追加 `--archive /path/to/sing-box-1.14.9-linux-amd64.tar.gz`。arm64 需使用对应压缩包。TLS 证书签发仍需要外网。
- 程序和私有配置放在 `/opt/genliks`，服务名为 `genliks.service`，证书状态位于 `/var/lib/genliks`。脚本仅管理自己的实例。同参重跑会复用密钥，参数不同、配置被手改或发现同名实例时会拒绝覆盖。当前版本未提供调整协议、轮换密钥、升级 sing-box 和自动卸载命令。
- 首次启动等待证书约 150 秒。失败时尝试停止本次启动的服务，保留已生成的凭据。先检查 A 记录、80/TCP 可达性、CAA 和系统时间，再按同一参数重试。
- 本机检查会验证 TCP 监听和适用的 TLS 证书，探测断开可能在日志中产生来自 127.0.0.1 的连接重置。UDP 仅检查端口占用。仅 Hysteria2 使用 TLS 时会另查证书缓存文件。请从外部网络逐个验证连接，尤其是 UDP，不要关闭证书验证来掩盖错误。

## 仅预览或导出已有配置

在有 Python 3 的 Linux 上可以离线预览。输出目录必须尚不存在。每次预览会生成新的随机凭据，预览结果不能用于之后的正式安装。

```bash
bash genliks.sh render node.example.com ./preview
```

对于独立维护的 sing-box 配置，原来的导出命令仍然可用。它读取 JSON 并向终端输出包含密钥的结果，不会启动服务。

```bash
bash gen-links.sh node.example.com /etc/sing-box/config.json
```

原导出脚本适用于单用户 VLESS、VMess、Trojan 的 TCP + TLS 基础配置、无混淆 Hysteria2 或传统单密码 SS。自定义 WS 路径、gRPC 服务名、REALITY、多用户、SS2022 等参数可能丢失。使用前请检查外部端点、UDP 和认证字段。

## 测试

在仓库根目录执行。基础测试只用 Python 标准库和 Bash，不需要 root。第二条命令还需要 PATH 中的 `sing-box` 和 `mihomo`。

```bash
python3 -m unittest discover -s tests -v
TEST_CORES=1 python3 -m unittest discover -s tests -v
```

维护测试覆盖交互默认值、软件源显示、升级失败、BBR 模块加载、写入失败恢复与已有配置保护，使用临时目录和模拟命令。导出测试遍历五种协议的 31 种非空组合，分别检查域名和 IPv4 的端点、凭据、订阅内容和文件权限。启用内核检查时同时运行 `sing-box check` 和 `mihomo -t`，不会启动公网服务。

在 Debian 13 amd64 隔离虚拟机中验证了首次交互安装、取消安装、使用本地测试仓库升级一个测试包、更新失败停止、BBR 重启后生效，以及旧版安装维护后重新导出的凭据一致性。另用临时受信证书验证了 Mihomo 回环通信。公网 ACME 签发和续期、Ubuntu、arm64、手机端 Shadowrocket、v2rayN 与 Clash 图形界面仍需实测。
