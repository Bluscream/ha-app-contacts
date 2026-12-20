"""Write Radicale config, users and rights; create the shared family book and link it into members' homes."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

DATA = Path("/data")
ROOT = DATA / "collections" / "collection-root"
FAMILY_BOOK = ROOT / "family" / "contacts"
SYNC_USER = "fritzsync"


def _book(path: Path, name: str) -> None:
    path.mkdir(parents=True)
    (path / ".Radicale.props").write_text(
        json.dumps({"tag": "VADDRESSBOOK", "D:displayname": name})
    )


def main() -> None:
    options = json.loads((DATA / "options.json").read_text())
    users = {u["username"]: u["password"] for u in options["users"] if u.get("password")}
    if not users:
        print("No user has a password yet: set one in the app configuration.", flush=True)

    sync_pw_file = DATA / "sync_password"
    if not sync_pw_file.exists():
        sync_pw_file.write_text(secrets.token_urlsafe(24))
        sync_pw_file.chmod(0o600)
    users[SYNC_USER] = sync_pw_file.read_text().strip()

    htpasswd = DATA / "users"
    htpasswd.write_text("".join(f"{name}:{pw}\n" for name, pw in users.items()))
    htpasswd.chmod(0o600)

    members = [m for m in options.get("family_members", []) if m in users]
    member_re = "|".join([*members, SYNC_USER])
    (DATA / "rights").write_text(
        f"""[root]
user: .+
collection:
permissions: R

[own-principal]
user: .+
collection: {{user}}
permissions: RW

[own-books]
user: .+
collection: {{user}}/[^/]+
permissions: rw

[family-principal]
user: ({member_re})
collection: family
permissions: R

[family-book]
user: ({member_re})
collection: family/[^/]+
permissions: rw
"""
    )

    (DATA / "radicale.conf").write_text(
        """[server]
hosts = 0.0.0.0:5232

[auth]
type = htpasswd
htpasswd_filename = /data/users
htpasswd_encryption = plain
delay = 2

[rights]
type = from_file
file = /data/rights

[storage]
filesystem_folder = /data/collections

[web]
type = internal

[logging]
level = info
"""
    )

    if not FAMILY_BOOK.exists():
        _book(FAMILY_BOOK, "Family")

    # Clients only discover books inside the user's own home, so link the family book there.
    for member in users:
        if member == SYNC_USER:
            continue
        home = ROOT / member
        home.mkdir(parents=True, exist_ok=True)
        if not (home / "contacts").exists():
            _book(home / "contacts", f"{member} (private)")
        link = home / "family"
        if member in members and not link.exists():
            link.symlink_to("../family/contacts")
        elif member not in members and link.is_symlink():
            link.unlink()


if __name__ == "__main__":
    main()
