#!/usr/bin/env bash
# Keep stdin connected to the SSH terminal, including when run via bash <(curl ...).
as_root() {
  if (( EUID == 0 )); then
    "$@"
  elif command -v sudo >/dev/null; then
    sudo -- "$@"
  else
    echo '请使用 root 或有 sudo 权限的账号运行。' >&2
    return 1
  fi
}

main() {
  set -euo pipefail
  export PATH=/usr/sbin:/usr/bin:/sbin:/bin
  local repo=https://github.com/Saberiiy/genliks.git
  local revision host
  if [[ ! -t 0 || $# != 0 ]]; then
    echo '请在交互式 Bash 终端中运行，不要传参数或使用 curl | bash。' >&2
    return 1
  fi
  if ! command -v git >/dev/null; then
    echo '未检测到 Git，正在通过 APT 安装 Git 和根证书。'
    as_root apt-get -o APT::Update::Error-Mode=any update
    as_root apt-get install -y --no-install-recommends git ca-certificates
  fi

  checkout=$(mktemp -d /tmp/genliks.XXXXXXXX)
  trap 'rm -rf -- "$checkout"' EXIT
  echo "正在克隆 $repo 的 main 分支…"
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
  export GIT_TERMINAL_PROMPT=0
  git clone --quiet --depth=1 --single-branch --branch main --no-tags "$repo" "$checkout"
  cd "$checkout"
  # Compare against the same snapshot even if main advances during installation.
  revision=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
  if [[ ! -f genliks.sh || -L genliks.sh || ! -s genliks.sh ]] ||
     ! git cat-file blob "$revision:genliks.sh" | cmp -s - genliks.sh; then
    echo 'genliks.sh 缺失或与 main 提交内容不符，已停止安装。' >&2
    return 1
  fi
  bash -n genliks.sh
  echo "genliks.sh 已核对，使用 main 提交 ${revision:0:12}。"

  read -r -p '请输入节点域名或公网 IPv4（回车取消）> ' host
  if [[ -z $host ]]; then
    echo '已取消安装。'
    return 0
  fi
  if [[ $host == -* ]]; then
    echo '请输入节点地址，不能填写命令选项。' >&2
    return 1
  fi
  as_root bash "$checkout/genliks.sh" install "$host"
}

main "$@"
