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
  local revision=ab36142235c1283145c8d818dc220bce5aa0599c
  local digest=8abfec400325a442c968a00e62b68fcc75e00806831d2211dc1723de1d8bcfa1
  local host
  if [[ ! -t 0 || $# != 0 ]]; then
    echo '请在交互式 Bash 终端中运行，不要传参数或使用 curl | bash。' >&2
    return 1
  fi
  if ! command -v git >/dev/null; then
    echo '未检测到 Git，正在通过 APT 安装 Git 和根证书。'
    as_root apt-get -o APT::Update::Error-Mode=any update
    as_root apt-get install -y --no-install-recommends git ca-certificates
  fi

  # Fetch the tested installer even if the default branch changes or the PR is squashed.
  checkout=$(mktemp -d /tmp/genliks.XXXXXXXX)
  trap 'rm -rf -- "$checkout"' EXIT
  echo "正在克隆 $repo 并校验安装脚本（${revision:0:12}）…"
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
  export GIT_TERMINAL_PROMPT=0
  git clone --quiet --depth=1 --no-checkout "$repo" "$checkout"
  cd "$checkout"
  git cat-file -e "$revision^{commit}" 2>/dev/null || git fetch --quiet --depth=1 origin "$revision"
  git checkout --quiet --detach "$revision"
  echo "$digest  genliks.sh" | sha256sum -c -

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
