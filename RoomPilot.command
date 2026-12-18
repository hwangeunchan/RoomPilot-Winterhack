#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ ! -x .venv/bin/python ]]; then
  echo 'Python 3.12 환경을 먼저 준비해 주세요. 설치 방법은 README.md에 있습니다.'
  exit 1
fi
echo '이 창을 열어 둔 상태에서 http://127.0.0.1:8765/ 에 접속하세요.'
exec .venv/bin/python -m src.main
