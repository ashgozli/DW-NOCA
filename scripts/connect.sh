#!/bin/bash
# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
# Opens a DW-NOCA that runs on another computer. Run it on your own computer; Ctrl-C disconnects, tasks continue.
# Usage: scripts/connect.sh user@server [desktop port on the server, default 6080] [desktop host, default 127.0.0.1]
set -euo pipefail
SERVER="${1:?Usage: connect.sh user@server [desktop port] [desktop host]}"
DESKTOP_PORT="${2:-6080}" DESKTOP_HOST="${3:-127.0.0.1}" PORT="${DESKWITNESS_PORT:-8765}"
[[ "$PORT" =~ ^[0-9]{1,5}$ ]] || { echo "DESKWITNESS_PORT must be a port number." >&2; exit 1; }

# Runs `deskwitness` on the server. What it prints comes back over ssh, so nothing of it is on a command line of this computer.
remote() { ssh "$SERVER" 'PATH="$HOME/.local/bin:$PATH" deskwitness '"$1"; }

# Is the program that answers on this computer's port the real page on the server, reached through the connection?
# The real page answers a new question with a value that only the server's own files can make, and `deskwitness prove` on the server
# says what that value must be. Another program that holds the port here cannot give it, so it never gets a sign-in link.
proven() {
  local question answer expected
  question="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  answer="$(curl -s -m 5 "http://127.0.0.1:$PORT/hello?q=$question" | python3 -c 'import json, sys; print(json.load(sys.stdin)["proof"])' 2>/dev/null)" || return 1
  [ -n "$answer" ] || return 1
  expected="$(remote "prove $question" 2>/dev/null)" || return 1
  [ "$answer" = "$expected" ]
}

# The link must not appear on a command line, where other accounts on this computer could read it. On a Mac it goes to the system over a pipe.
# Elsewhere every way to open a browser takes the link as an argument of a command, so there it is printed for you to open.
show() {
  if [ "$(uname)" = Darwin ] && printf 'open location "%s"\n' "$1" | osascript >/dev/null 2>&1; then return; fi
  printf 'Open this link in your browser. It works once, for two minutes:\n%s\n' "$1"
}

open_when_ready() {
  local link
  for _ in $(seq 60); do
    if proven; then
      # The link signs one browser in, once, within two minutes, so it is asked for only now.
      link="$(remote link)" || { echo "The server gave no sign-in link. Run \`deskwitness link\` there to see why." >&2; return; }
      # Only a link to the page on this computer's own port is opened, whatever came back.
      if [[ "$link" =~ ^http://127\.0\.0\.1:$PORT/\?key=[A-Za-z0-9_-]{20,200}$ ]]; then show "$link"; else echo "The server did not answer with a sign-in link." >&2; fi
      return
    fi
    sleep 1
  done
  echo "DW-NOCA does not answer through the connection. Is deskwitness running on $SERVER, and is port $PORT on this computer free?" >&2
}
open_when_ready &

trap 'exit 0' INT TERM
while true; do
  ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
    -L "127.0.0.1:$PORT:127.0.0.1:$PORT" -L "127.0.0.1:$DESKTOP_PORT:$DESKTOP_HOST:$DESKTOP_PORT" "$SERVER" || true
  echo "$(date +%T) connection closed, reconnecting" >&2
  sleep 3
done
