#!/bin/sh
# Generate Radicale config/users/rights from the app options, then run Radicale, nginx and the sync.
set -eu
python3 -I /usr/local/lib/contacts/setup.py
nginx
python3 -I /usr/local/lib/contacts/fritzsync.py &
exec python3 -m radicale --config /data/radicale.conf
