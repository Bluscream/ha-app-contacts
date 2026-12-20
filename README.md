# Contacts (Radicale) for Home Assistant

A Home Assistant app (add-on) that hosts your contacts yourself, without Google:

- **Private address book per person** plus a **shared Family book** every family member sees.
- Full vCards: any number of phones, emails, addresses, birthdays, notes.
- **Two-way sync with a FRITZ!Box phonebook** (TR-064), so calls on the box show names from the Family book and box edits flow back.
- **Sidebar panel** in Home Assistant (Radicale web UI through ingress).
- CardDAV on port `5232` for phones and desktop clients.

## Install

1. Settings → Apps → App store → ⋮ → Repositories → add `https://github.com/Bluscream/ha-app-contacts`.
2. Install **Contacts (Radicale)**, set users and passwords in the configuration, start it.

## Configuration

| Option | Meaning |
| --- | --- |
| `users` | `username` + `password` per person; each gets `/<username>/contacts/` (private). |
| `family_members` | Usernames that see and edit the shared Family book (`/<username>/family/`). |
| `fritzbox` | `enabled`, `host`, `username`, `password`, `phonebook_id` (0 = first phonebook). Use a FRITZ!Box user with only the phonebook/telephony right. |
| `sync_interval` | Seconds between FRITZ!Box sync runs (60–86400, default 300). |

## Clients

- **Android**: [DAVx⁵](https://f-droid.org/packages/at.bitfire.davdroid/) → login with URL and user name → `http://<ha-host>:5232/`; pick both books. Contacts then appear in the normal Contacts app.
- **iOS / macOS**: Settings → Contacts → Accounts → Add → Other → CardDAV, server `<ha-host>:5232`.
- **Thunderbird**: New address book → CardDAV.
- **Birthdays in Home Assistant**: e.g. the `carddav_bday_calendar` integration pointed at the same books.

Port 5232 is plain HTTP. Use it on a trusted network or over a VPN such as Tailscale, or put a TLS proxy in front.

## FRITZ!Box sync behaviour

- Syncs name, phone numbers and emails between the Family book and one FRITZ!Box phonebook. Fields the box can't hold (birthday, address, notes) stay untouched in the book.
- If both sides changed a contact, the address book wins.
- Internal extensions (`intern`), quick dial and vanity numbers stay on the box. Book contacts without a phone number stay book-only.
- A run that would delete more than 30 % of linked contacts is skipped entirely.
- Progress is saved after every change, so a failed run never creates duplicates; if the state file is lost, existing contacts are re-matched instead of copied again.
- After three failed runs in a row, a Home Assistant notification appears; it clears itself when sync recovers.

## Known limits

- Every family member can delete the whole Family book (Radicale cannot separate "edit entries" from "delete collection"). Keep app backups on.
- Passwords are stored in plain text in the app's data, like all app options.

## Tests

```sh
python3 tests/test_fritzsync.py
```

## License

MIT
