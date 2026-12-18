#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ ! -x .venv/bin/python || ! -f data/seeds.json ]]; then
  echo "이미 등록한 에이전트의 원래 프로젝트에서 실행하세요. 신규 설치와 등록은 README.md를 참고하세요."
  exit 1
fi
if ! .venv/bin/python -c 'import socket
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 18765))' 2>/dev/null; then
  echo "18765 포트가 사용 중입니다. 기존 메일함을 확인하세요."
  exit 1
fi
echo "Agentverse 메일함을 연결합니다. 채팅을 받으려면 이 창을 열어 두세요."
exec .venv/bin/python -m src.main --mailbox --port 18765
