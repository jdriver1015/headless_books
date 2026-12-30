#!/bin/bash
# Runs the books app as its own user, and the Cloudflare tunnel beside it when TUNNEL_TOKEN is set.
set -eu
: "${BOOKS_HOSTS:?set BOOKS_HOSTS to the address people will use, for example books.example.com}"
mkdir -p /data
chown books /data
chmod 700 /data
as_books="setpriv --reuid=books --regid=books --init-groups"

# The app listens only inside the machine, so the tunnel is the only way in.
env -u TUNNEL_TOKEN $as_books python -m books serve --host "${BOOKS_BIND:-127.0.0.1}" --port 8080 &
if [ -n "${TUNNEL_TOKEN:-}" ]; then
    $as_books cloudflared tunnel --no-autoupdate run &
fi

trap 'kill $(jobs -p) 2>/dev/null || true' TERM INT
status=0
wait -n || status=$?  # if either stops, stop the machine so it is restarted
kill $(jobs -p) 2>/dev/null || true
exit $status
