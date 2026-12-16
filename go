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
  local repo=https://github.com/Saberiiy/genlinks.git
  local revision
  if [[ ! -t 0 || $# != 0 ]]; then
    echo '请在交互式 Bash 终端中运行，不要传参数或使用 curl | bash。' >&2
    return 1
  fi
  if ! command -v git >/dev/null; then
    echo '未检测到 Git，正在通过 APT 安装 Git 和根证书。'
    as_root apt-get -o APT::Update::Error-Mode=any update
    as_root apt-get install -y --no-install-recommends git ca-certificates
  fi

  checkout=$(mktemp -d /tmp/genlinks.XXXXXXXX)
  trap 'rm -rf -- "$checkout"' EXIT
  echo "正在克隆 $repo 的 main 分支…"
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
  export GIT_TERMINAL_PROMPT=0
  git clone --quiet --depth=1 --single-branch --branch main --no-tags "$repo" "$checkout"
  cd "$checkout"
  # Compare against the same snapshot even if main advances during installation.
  revision=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
  if [[ ! -f genlinks.sh || -L genlinks.sh || ! -s genlinks.sh ]] ||
     ! git cat-file blob "$revision:genlinks.sh" | cmp -s - genlinks.sh; then
    echo 'genlinks.sh 缺失或与 main 提交内容不符，已停止安装。' >&2
    return 1
  fi
  bash -n genlinks.sh
  echo "genlinks.sh 已核对，使用 main 提交 ${revision:0:12}。"

  as_root bash "$checkout/genlinks.sh" install
}

main "$@"
