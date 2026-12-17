# genlinks

在 Debian 或 Ubuntu VPS 上，用一个脚本安装 sing-box 并导出小火箭和 Mihomo 客户端配置。默认创建 **VLESS + TCP + Vision + REALITY** 和 **Hysteria2**。SS-2022、Trojan 在菜单中可选。新安装不再提供 VMess、普通 VLESS + TLS 或传统 Shadowsocks。

## 一键部署

用 root 或有 sudo 权限的账号登录 Debian / Ubuntu，确保已安装 curl 和根证书。一键部署命令会直接运行 [main 分支的启动脚本](https://github.com/Saberiiy/genlinks/blob/main/go)。请先查看脚本，确认信任后在 Bash 终端中执行。

```bash
bash <(curl -fsSL https://github.com/Saberiiy/genlinks/raw/main/go)
```

启动脚本会在私有临时目录浅克隆 `main` 的最新提交，显示提交编号，核对 `genlinks.sh` 与该提交中的文件后运行 `install`。如果缺少启动所需的 Git 或 Python 3，会先通过 APT 补装。退出时清理临时仓库。

**已有安装**　项目已从 `genliks` 更名为 `genlinks`。检测到原有安装时，脚本跳过首次部署流程，核对服务和配置，按需重试启动并重新导出。不会自动迁移目录、改名服务或更换密钥。已有节点无需为改名重装。请用下文的[新版管理脚本](#手动下载管理脚本)管理原实例。

| 安装方式 | systemd 服务 | 客户端文件目录 | 证书状态目录 |
| --- | --- | --- | --- |
| 新安装 | `genlinks.service` | `/opt/genlinks/private/clients/` | `/var/lib/genlinks` |
| 沿用原安装 | `genliks.service` | `/opt/genliks/private/clients/` | `/var/lib/genliks` |

原名称下使用当前配置格式（schema 2）的节点支持复用、检查、导出和卸载。更早的协议配置（schema 1）仍可检查主机环境和安全卸载，无法直接导出。若检测到新旧两套安装痕迹，脚本会停止安装、导出和卸载。请先核对两个服务和目录的归属。不要手动重命名目录或服务文件。

**首次安装**

0. **系统准备**　查看系统、APT 源、时间同步、防火墙、SSH 和 BBR 状态。先决定是否升级系统包，升级完成或跳过后再选择是否启用 BBR。脚本会补齐缺少的 `ca-certificates` 和 `openssl`。这一步不询问节点信息，也不检查节点端口。若系统提示需要重启，直接回车可暂停，手动重启后重新运行上面的命令。
1. **节点信息与检查**　输入节点域名，留空回车取消。选择协议组合，默认双节点需再填写独立的 REALITY 握手站点。脚本检查所选端口能否绑定、DNS 解析和握手站点的受信 TLS 1.3 连接及 HTTP/2 协商。检查失败可重新填写，无需重复系统准备。
2. **确认并部署**　核对节点地址和协议后确认。脚本复查端口，生成配置，下载并校验 sing-box，启动服务，按需等待证书，最后导出客户端文件。取消部署会保留已完成的系统操作。

看到“客户端文件”及保存路径后，按[取回和导入配置](#取回和导入配置)中的 macOS 或 Windows 步骤下载到自己的电脑。

第 0 步结束时，会在重启提示和节点配置之前显示**系统准备状态汇总**。单独运行 `prepare` 也会显示。系统更新一栏记录本次是否执行了升级，其他各项按操作后的实际状态显示。

```text
──────── 系统准备状态汇总 ────────
系统版本     Debian GNU/Linux 13 (trixie)
系统更新     ✓ 已完成
TCP BBR      ✓ 已启用
OpenSSL      ✓ 已安装
根证书       ✓ 已就绪
时间同步     ✓ 已同步
需要重启     未检测到重启标记
──────────────────────────────────
```

请不要在命令前加 `sudo` 或改成 `curl | bash`。启动脚本会按需调用 sudo，并为交互菜单保留终端输入。如需在执行前查看管理脚本的内容，请使用下文的手动下载方式。

## 准备节点和握手站点

- **节点地址**（示例 `node.example.com`）由客户端连接。推荐使用一个直连 VPS 公网 IPv4 的独立域名，只保留一条 A 记录。不要开启 CDN 代理或使用多地址、AAAA 和公网端口映射。也可直接填写 VPS 的公网 IPv4，涉及证书时请留意下文的短期证书提示。
- **REALITY 握手站点**（示例 `site.example.net`）仅在选择 VLESS 时需要。请填写你有权使用的另一个 HTTPS 站点的域名。它需要支持 TLS 1.3 和 HTTP/2，能从这台 VPS 访问 443/TCP，证书受信且解析到不同的公网地址。只填域名，不带协议、路径或端口。若 TLS 握手未通过 ALPN 协商出 `h2`，检查会失败。
- 使用支持 systemd 249 或更新版本的 x86_64 或 arm64 系统，确认时间同步，按[所选协议](#协议和端口)放行云安全组和本机防火墙。默认组合使用 **80/TCP、443/TCP 和 443/UDP**。单独使用 REALITY 或 SS-2022 可以把节点地址填成公网 IPv4，无需给节点申请证书。

## 手动下载管理脚本

在 VPS 上用自己的私有目录操作。下文的 `sudo` 在以 root 登录时可以省略。脚本使用系统 Python 3 和 OpenSSL，首次安装缺 Python 3 或根证书时会尝试通过 APT 补装。安装前核对软件源和脚本内容。

```bash
(
  set -e
  tmp=$(mktemp ./genlinks.sh.XXXXXXXX)
  trap 'rm -f -- "$tmp"' EXIT
  curl -fsSL https://raw.githubusercontent.com/Saberiiy/genlinks/main/genlinks.sh -o "$tmp"
  test -s "$tmp"
  bash -n "$tmp"
  mv -fT -- "$tmp" ./genlinks.sh
  echo '已下载 main 分支的 genlinks.sh'
)
```

每次执行上面的命令都会下载 [main 分支的管理脚本](https://github.com/Saberiiy/genlinks/blob/main/genlinks.sh)。下载成功、文件非空且通过 Bash 语法检查后才替换本地文件，不会更改正在运行的节点。下文的安装、导出和卸载命令使用这个本地副本。要同步最新版本，请重新执行下载命令。

两种方式都信任 GitHub 上的 `main` 分支。脚本内容检查不能验证发布者身份。安装 sing-box 时仍会核对官方压缩包的 SHA-256。

## 已有节点，彻底清空再重装

**全新 VPS 可跳过卸载。** 旧版创建的实例可以用新版脚本清除。新版不会把旧配置自动转换为新协议。删除前请确认有独立可用的 SSH 连接，并准备好新节点的地址和证书条件。

```bash
# 可选，先查看本机节点数与待删除路径
sudo bash ./genlinks.sh uninstall --dry-run

# 正式执行，必须在终端输入大写 DELETE 才会删除
sudo bash ./genlinks.sh uninstall
```

未输入 `DELETE` 就会取消。确认后停止服务并撤销开机启动，永久删除本实例的服务文件、程序、节点配置、全部密钥、客户端导出文件和证书状态。**不创建备份。旧链接全部失效。** 以下列出新安装的删除范围。原名称安装只处理对应的 `genliks` 路径和服务，请以 `--dry-run` 的输出为准。

- `/etc/systemd/system/genlinks.service` 及其开机启动链接
- `/opt/genlinks`
- `/var/lib/genlinks` 和 systemd 动态用户对应的 `/var/lib/private/genlinks`

脚本会检查服务内容、目录和链接，发现不匹配会停止。不删除其他软件部署的节点、其他目录的副本、系统日志或客户端上已导入的条目。保留下载的脚本、BBR、SSH、防火墙和系统软件包。若移除了旧协议，请自行关闭不再使用的入站端口。证书需要重新申请，避免反复卸载触发签发频率限制。

## 全新安装

下载管理脚本后，在交互终端运行以下命令。系统准备完成后再填写节点地址。清空旧实例后也可使用同一条命令。每次全新安装独立生成随机凭据。

```bash
sudo bash ./genlinks.sh install
```

| 菜单编号 | 新建节点 |
| --- | --- |
| 1 或回车 | VLESS Vision + REALITY、Hysteria2 |
| 2 | 默认组合和 SS-2022 |
| 3 | 默认组合和 Trojan |
| 4 | 全部四种 |
| 5 / 6 / 7 / 8 | 分别只建 VLESS Reality、Hysteria2、SS-2022、Trojan |
| 0 | 取消安装 |

仍可使用 `sudo bash ./genlinks.sh install node.example.com` 预填节点地址。选择 VLESS 后会提示填写握手站点，通过检查后再确认部署。新安装的客户端配置位于 `/opt/genlinks/private/clients/`，重装后务必重新导入。

也可以显式指定协议跳过菜单。以下是三种独立的首次安装方式，任选一条，示例域名请替换。非交互安装如果选择 VLESS，必须提供 `--reality-server`。

```bash
sudo bash ./genlinks.sh install node.example.com --protocols vless,hysteria2 --reality-server site.example.net
sudo bash ./genlinks.sh install node.example.com --protocols vless,hysteria2,ss2022,trojan --reality-server site.example.net
sudo bash ./genlinks.sh install node.example.com --protocols ss2022
```

## 协议和端口

| 参数 | 协议 | 入站端口 |
| --- | --- | --- |
| `vless` | VLESS + TCP + xtls-rprx-vision + REALITY | 443/TCP |
| `hysteria2` | QUIC + TLS，未认证的 HTTP/3 请求返回本地静态页面 | 443/UDP |
| `ss2022` | Shadowsocks 2022-blake3-aes-256-gcm，32 字节随机密钥 | 8388/TCP 和 8388/UDP |
| `trojan` | Trojan + TCP + TLS | 8443/TCP |
| 选用 Hysteria2 或 Trojan | Let's Encrypt HTTP-01 申请证书及续期 | 80/TCP |

两个默认节点可共用端口号 443，使用的传输协议不同。TCP 与 UDP 在同一台 VPS 上共用服务器和 IP，实际表现取决于网络与客户端。Hysteria2 可能受 UDP 限制。系统 TCP BBR 不直接改变 QUIC 拥塞控制。脚本不保证特定速度或可达性。

Hysteria2 和 Trojan 共用 sing-box 管理的证书。请持续保留 80/TCP 以供续期。证书域名通常会出现在公开的证书透明度日志中。SS-2022 可简写为 `ss`，需要客户端支持该加密方式。VLESS 在本机通过 OpenSSL 从 X25519 私钥导出公钥，客户端只收到公钥、short ID 等连接参数，不包含服务端私钥。

## 证书有效期和自动续期

使用公网 IPv4 地址搭配 Hysteria2 或 Trojan 时，[sing-box 1.14.9](https://github.com/SagerNet/sing-box/blob/v1.14.9/service/acme/service.go#L123-L126) 会自动选择 Let's Encrypt 的 `shortlived` 配置。IP 证书有效期约 6 天，具体以签发结果为准。首次交互安装会额外询问是否继续，回车返回第 1 步重填，输入 `y` 接受。非交互安装和离线预览只显示提醒。仅用 REALITY 或 SS-2022 时无需申请这张证书。

安装和导出成功时会显示证书摘要。以 root 身份运行 `sudo bash ./genlinks.sh check` 时，若检测到安装目录，脚本会在环境报告后附带检查证书。遇到旧版节点、尚未签发的证书或配置不一致时，会向标准错误输出“证书检查跳过”和原因。环境检查完成后仍返回 `0`，这不代表证书有效。

需要根据退出码判断证书状态时，请先按上文下载管理脚本，再单独运行 `cert`。

```bash
sudo bash ./genlinks.sh cert
```

命令只读检查本地缓存中的证书链、节点域名或 IP、到期时间（UTC）、剩余有效期和服务运行状态。它不会发起签发、重启服务、改写配置或打印密钥。若缓存中有与当前证书匹配的 ACME 续期信息（ARI），还会显示计划时间。缺少计划时仍可自动续期。计划时间不能证明续期成功，也无法证明公网 80/TCP 可达。

| `cert` 退出码 | 含义 |
| --- | --- |
| `0` | 当前证书有效且未触发告警，或当前组合无需 ACME 证书 |
| `1` | 证书缺失、解析或验证失败、服务未运行或检查无法完成 |
| `2` | 证书仍有效，但已到计划续期时间或临近到期 |

预警阈值取证书总有效期的三分之一和 7 天中较短的时间，仅用于提醒。若有告警，请先核对系统时间、域名解析、80/TCP 公网可达性和 `sudo journalctl -u genlinks -n 50 --no-pager` 中的续期日志。原有服务使用 `-u genliks`。避免反复卸载和申请证书。

## 主机检查、系统更新与 BBR

检查与维护需要 Python 3。这两个命令只处理主机环境，不会转换已有协议。

| 命令 | 作用 |
| --- | --- |
| `sudo bash genlinks.sh check` | 只检查本机，不更新软件包、不加载 BBR 模块、不写配置 |
| `sudo bash genlinks.sh prepare` | 在终端分别询问是否升级系统包、是否启用 BBR，默认均为否 |
| `sudo bash genlinks.sh prepare --bbr` | 只启用并持久化 BBR |
| `sudo bash genlinks.sh prepare --update` | 只刷新 APT 索引和升级系统包 |
| `sudo bash genlinks.sh prepare --update --bbr` | 先升级系统包，再设置 BBR |

**交互行为**　首次 `install` 与 `prepare` 会显示环境检查。系统更新和启用 BBR 均默认跳过。已有安装的系统维护请单独运行 `prepare`。单独运行 `prepare` 默认不检查节点端口，可通过 `--protocols` 指定要检查的协议。

**自动化**　首次 `install` 也支持 `--update` 和 `--bbr`。指定任一选项时，只做明确指定的维护操作，跳过两项维护提问。在交互终端中仍需核对 APT 升级清单和最终部署确认。非交互首次安装必须提供节点地址，选择 VLESS 时还须提供 `--reality-server`。非交互模式跳过未指定的维护操作和最终确认，显式指定 `--update` 时 APT 会自动确认并保留本地修改过的配置文件。

**检查范围**　脚本显示系统和内核版本、APT 源主机名、基于本地索引的模拟升级结果、时间同步、主机防火墙、SSH 全局配置、端口和当前 TCP 拥塞控制。加 `--protocols ss` 等参数可缩小端口检查范围。已有节点占用对应端口是正常现象。缺少工具或权限时，部分状态会显示未知。索引可能过期，security 标记数量仅供参考。这里无法检查云安全组、证明镜像可信或排除后门。

**系统更新**　先核对软件源并备份重要数据。脚本运行 `apt-get update` 和 `apt-get --with-new-pkgs --no-remove upgrade`，会升级可更新的系统包，可能重启部分服务。APT 失败时停止后续步骤。脚本不会自动重启主机、切换发行版、清理软件包或升级独立安装的 sing-box。若存在 `/run/reboot-required`，首次交互安装默认暂停，输入 `y` 可继续。非交互安装只提示并继续。该标记也可能来自内核以外的软件包。

**BBR**　脚本只使用当前内核，必要时调用 `modprobe tcp_bbr`。它为全机新 TCP 连接设置默认拥塞控制，保留原有队列规则，不直接控制 Hysteria2 的 QUIC/UDP 传输。启用后会读回验证，并写入 `/etc/sysctl.d/99-genlinks-bbr.conf`。已存在且内容匹配的旧文件 `/etc/sysctl.d/99-genliks-bbr.conf` 会原样复用。文件内容不匹配或两份配置并存时，脚本拒绝修改 BBR。内核不支持或容器禁止写入时，`prepare` 返回失败，首次 `install` 则给出警告并继续部署。

重启后用 `cat /proc/sys/net/ipv4/tcp_congestion_control` 确认输出为 `bbr`。若被其他系统策略覆盖，请检查本机 sysctl 配置。要恢复原设置，请先确认上述文件由本脚本创建，再将其移出 `/etc/sysctl.d/`，并用 `sudo sysctl -w net.ipv4.tcp_congestion_control=原算法` 恢复启用前记录的算法。

## 取回和导入配置
```
scp -P 端口号 用户名@服务器IP:远程文件路径 本地保存路径
```

**在自己的电脑上新开一个终端窗口执行下载命令。** 已登录 VPS 的 SSH 窗口可以保留。下面用 `scp` 通过 SSH 把整个 `clients` 文件夹复制到电脑的“下载”目录。重复下载会覆盖同名文件，保存多台 VPS 的配置时请先给已有的 `clients` 文件夹改名。

- 将 `203.0.113.10` 和 `2222` 换成平时 SSH 登录 VPS 使用的地址和端口。默认端口为 `22`。`scp` 用大写 `-P` 指定端口，`ssh` 用小写 `-p`。
- 以脚本输出的路径为准。新安装使用 `/opt/genlinks/private/clients`，改名前的安装请将命令中的路径换成 `/opt/genliks/private/clients`。
- 示例假设你平时就能用 `root` 登录。首次连接请核对 SSH 主机指纹，再按提示输入密码或使用已有密钥。若平时用 `-i` 指定私钥，请在 `-r` 后加上 `-i "本机私钥路径"`。

### macOS

在“终端”中按 `Command + N` 新开窗口，执行以下命令。下载完成后，访达会打开 `~/Downloads/clients`。

```bash
scp -P 2222 -r root@203.0.113.10:/opt/genlinks/private/clients "$HOME/Downloads/" && open "$HOME/Downloads/clients"
```

### Windows 10 / 11

在开始菜单打开 **PowerShell**，执行以下命令。下载完成后，文件资源管理器会打开用户目录下的 `Downloads\clients`。如果改过“下载”目录的位置，请把第一行的路径改为实际位置。

```powershell
$downloads = Join-Path $env:USERPROFILE 'Downloads'
scp.exe -P 2222 -r root@203.0.113.10:/opt/genlinks/private/clients "$downloads"
if ($LASTEXITCODE -eq 0) { Invoke-Item -LiteralPath (Join-Path $downloads 'clients') }
```

如果提示找不到 `scp.exe`，在 Windows 设置中搜索“可选功能”，安装 **OpenSSH 客户端** 后重新打开 PowerShell。也可以用 WinSCP 选择 **SFTP**，填写相同的 SSH 地址、端口和账号，登录后将远端的 `clients` 文件夹拖到本地。

**遇到 `Permission denied` 时**，先确认 SSH 账号和目录读取权限。VPS 上的目录默认权限为 `0700`，文件为 `0600`。普通账号可通过已授权的 `sudo` 读取指定文件，但 `scp` 不会自动调用远端的 `sudo`。请勿为下载而开放 root 登录或放宽目录权限。

### 小火箭如何添加节点

1. 在使用 Shadowrocket 的设备上打开 `links.txt`。如果文件在 Mac 上，可以用隔空投送将它传到自己的 iPhone。
2. 复制一整行节点链接，从 `vless://`、`hysteria2://`、`ss://` 或 `trojan://` 开头一直复制到该行末尾。
3. 打开 Shadowrocket，按提示添加节点。如果没有提示，在首页点“粘贴”。添加其他节点时重复以上操作。

首页的“导入…”可用于恢复 Shadowrocket 自己导出的 `.json` 节点备份，具体入口随版本而异。脚本目前只生成下表中的三个文件。**请勿将 `links.txt` 改名为 `.json`，也不要导入 VPS 上的 `server.json`。** 参见社区手册的[添加节点](https://github.com/LOWERTOP/Shadowrocket#添加节点)和[节点数据管理](https://github.com/LOWERTOP/Shadowrocket#节点数据管理)。

### 导出文件用途

| 文件 | 建议用法 |
| --- | --- |
| `links.txt` | 每行一条节点链接，可复制到 Shadowrocket（小火箭）或 v2rayN 中添加节点 |
| `subscription.b64` | URI 列表的 Base64 文本，供支持这种格式的客户端读取。脚本不会创建在线订阅网址 |
| `mihomo.yaml` | 用 Clash Verge Rev 等 Mihomo 客户端导入本地配置，在 PROXY 组选择节点。默认所有流量使用所选节点，已有分流规则时请先备份 |

Hysteria2 和 Trojan 使用域名时，三个文件都保留域名作为 `sni`。使用公网 IPv4 时，导出会省略 `sni`，客户端仍需校验证书中的 IP 地址。VLESS REALITY 始终使用握手站点的域名作为 SNI。

已安装的节点可用新版脚本执行下方的 `export` 命令，再将新文件导入客户端。无需重建节点或更换密钥。仓库中历史文件 `gen-links.sh` 无法正确转换本版协议，请勿用它读取本版配置。

**三个文件都包含认证信息。** Base64 可以直接解码。不要上传到公开仓库、在线转换站或公共文件服务器。不要分发服务端的 `settings.json`、`server.json` 或证书目录。

## 管理和排查

下面的 `systemctl` 和 `journalctl` 命令适用于新安装。若服务名仍为 `genliks.service`，把这两类命令中的服务名换成 `genliks`。管理脚本统一使用 `genlinks.sh`。

```bash
# 用相同凭据重新导出
sudo bash genlinks.sh export

# 查看服务状态和最近日志
sudo systemctl status genlinks --no-pager
sudo journalctl -u genlinks -n 50 --no-pager

# 如需停用，保留文件并关闭开机启动
sudo systemctl disable --now genlinks
```

- 安装会校验 [sing-box 1.14.9 官方压缩包](https://github.com/SagerNet/sing-box/releases/tag/v1.14.9) 的 SHA-256。在无法访问 GitHub 的 VPS 上，可给安装命令追加 `--archive /path/to/sing-box-1.14.9-linux-amd64.tar.gz`。arm64 需使用对应压缩包。TLS 证书签发仍需要外网。
- 新安装的程序和私有配置放在 `/opt/genlinks`，服务名为 `genlinks.service`，证书状态位于 `/var/lib/genlinks`。脚本仅管理自己的实例。同参重跑会复用密钥，参数不同、配置被手改或发现同名实例时会拒绝覆盖。如需彻底更换协议或凭据，请按上文先卸载再全新安装。
- 首次启动等待证书约 150 秒。失败时尝试停止本次启动的服务，保留已生成的凭据。先检查 A 记录、80/TCP 可达性、CAA 和系统时间，再按同一参数重试。
- 本机检查会验证 TCP 监听和 Trojan 的 TLS 证书，探测断开可能在日志中产生来自 127.0.0.1 的连接重置。Hysteria2 和 Trojan 都会核对本机 ACME 证书缓存。UDP 仅检查端口占用。REALITY 的 TCP 连通检查无法证明客户端认证成功。请从外部网络逐个验证连接，尤其是 UDP，不要关闭证书验证来掩盖错误。

## 离线预览与测试

Linux 上需要 Python 3、Bash 和 OpenSSL。预览会生成一套独立的随机凭据，目录必须不存在。此操作不联网，不会安装程序或启动服务。

```bash
bash ./genlinks.sh render node.example.com ./preview --reality-server site.example.net
```

在仓库根目录执行测试。第二条命令还需要 PATH 中有 sing-box 和 Mihomo。

```bash
python3 -m unittest discover -s tests -v
TEST_CORES=1 python3 -m unittest discover -s tests -v
```

导出测试遍历四种协议的 15 种非空组合，各用域名和 IPv4 验证，共 30 组。维护和卸载测试使用模拟命令和临时目录，覆盖取消操作、目录归属、异常链接和停止服务失败等情况。

在 Debian 13 amd64 离线虚拟机中，用预置测试证书验证了清空旧版五个节点、重新安装默认两个节点、新密钥生成、再次导出和重复卸载。另用有效期 6 天的测试 IP 证书验证了重填地址、有效期检查、停服告警以及检查前后配置和密钥不变。四种节点的 YAML、Base64 和 UDP 传输已通过本机回环验证。公网 ACME 申请和续期、Ubuntu、arm64、手机端 Shadowrocket 和 Clash 图形界面仍需实测。
