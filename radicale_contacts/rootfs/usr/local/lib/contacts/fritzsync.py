"""Two-way sync between the shared Radicale "Family" address book and a FRITZ!Box phonebook.

Polls both sides. Each linked pair remembers the hash of the fields both sides share (name,
phone numbers, emails) from the last sync, so a change is attributed to the side whose current
hash differs. When both changed, the address book wins (it holds the richer card). Fields the
FRITZ!Box cannot store (birthday, address, notes, ...) are never touched on the address book
side, and FRITZ!Box-only details (quick dial, vanity, internal extensions) are kept on the box.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import requests
import vobject
from fritzconnection import FritzConnection

logging.basicConfig(level=logging.INFO, format="%(asctime)s fritzsync %(levelname)s %(message)s")
LOG = logging.getLogger("fritzsync")

DATA = Path("/data")
STATE = DATA / "fritzsync_state.json"
BOOK = "http://127.0.0.1:5232/family/contacts/"
SERVICE = "X_AVM-DE_OnTel1"
MAX_DELETE_SHARE = 0.3  # refuse a cycle that would delete more than this share of pairs

# FRITZ!Box number type <-> vCard TEL types
FB_TO_VCARD = {"home": ["HOME", "VOICE"], "mobile": ["CELL"], "work": ["WORK", "VOICE"],
               "fax_work": ["WORK", "FAX"], "": ["VOICE"], "other": ["VOICE"], "memo": ["VOICE"]}


def vcard_to_fb_type(types: list[str]) -> str:
    upper = {t.upper() for t in types}
    if "FAX" in upper:
        return "fax_work"
    if "CELL" in upper:
        return "mobile"
    if "WORK" in upper:
        return "work"
    if "HOME" in upper:
        return "home"
    return "other"


def norm_number(number: str) -> str:
    return re.sub(r"[^\d+*#]", "", number)


@dataclass
class Card:
    """The fields both sides can store."""

    name: str
    numbers: list[tuple[str, str]]  # (fb type, number as written)
    emails: list[str] = field(default_factory=list)

    def digest(self) -> str:
        canon = {
            "n": self.name.strip(),
            # "", "memo" and "other" all map to a plain VOICE number, so compare them as one
            "t": sorted((t if t in ("home", "mobile", "work", "fax_work") else "other", norm_number(n))
                        for t, n in self.numbers),
            "e": sorted(e.strip().lower() for e in self.emails),
        }
        return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------- FRITZ!Box side

class FritzSide:
    def __init__(self, host: str, user: str, password: str, book_id: int) -> None:
        self.fc = FritzConnection(address=host, user=user, password=password, timeout=30)
        self.book_id = book_id
        self.raw: dict[str, ET.Element] = {}

    def load(self) -> dict[str, Card]:
        url = self.fc.call_action(SERVICE, "GetPhonebook", NewPhonebookID=self.book_id)["NewPhonebookURL"]
        root = ET.fromstring(self.fc.session.get(url, timeout=30).content)
        cards: dict[str, Card] = {}
        self.raw = {}
        for contact in root.iter("contact"):
            uid = (contact.findtext("uniqueid") or "").strip()
            numbers = [(n.get("type", ""), (n.text or "").strip()) for n in contact.iter("number")]
            shared = [(t, n) for t, n in numbers if t != "intern" and n]
            if not uid or not shared:
                continue  # internal extensions and empty entries stay FRITZ!Box-only
            emails = [(e.text or "").strip() for e in contact.iter("email") if (e.text or "").strip()]
            name = (contact.findtext("person/realName") or "").strip()
            cards[uid] = Card(name, shared, emails)
            self.raw[uid] = contact
        return cards

    def write(self, card: Card, uid: str | None) -> str:
        old = self.raw.get(uid) if uid else None
        keep: dict[str, ET.Element] = {}
        extra: list[ET.Element] = []
        if old is not None:
            for n in old.iter("number"):
                if n.get("type") == "intern":
                    extra.append(n)
                else:
                    keep[norm_number(n.text or "")] = n
        parts = []
        for i, (ntype, number) in enumerate(card.numbers):
            prev = keep.get(norm_number(number))
            quick = f' quickdial="{escape(prev.get("quickdial"))}"' if prev is not None and prev.get("quickdial") else ""
            vanity = escape(prev.get("vanity", "")) if prev is not None else ""
            prio = "1" if i == 0 else "0"
            parts.append(f'<number type="{ntype}" prio="{prio}" id="{i}" vanity="{vanity}"{quick}>{escape(number)}</number>')
        for j, n in enumerate(extra, start=len(parts)):
            parts.append(f'<number type="intern" prio="0" id="{j}">{escape(n.text or "")}</number>')
        mails = "".join(f'<email classifier="private" id="{k}">{escape(e)}</email>' for k, e in enumerate(card.emails))
        uid_xml = f"<uniqueid>{uid}</uniqueid>" if uid else ""
        category = escape((old.findtext("category") or "0").strip()) if old is not None else "0"
        image = (old.findtext("person/imageURL") or "").strip() if old is not None else ""
        image_xml = f"<imageURL>{escape(image)}</imageURL>" if image else ""
        xml = (f"<?xml version=\"1.0\" encoding=\"utf-8\"?><contact><category>{category}</category>"
               f"<person><realName>{escape(card.name)}</realName>{image_xml}</person>{uid_xml}"
               f"<telephony>{''.join(parts)}</telephony><services>{mails}</services></contact>")
        result = self.fc.call_action(SERVICE, "SetPhonebookEntryUID",
                                     NewPhonebookID=self.book_id, NewPhonebookEntryData=xml)
        return str(result.get("NewPhonebookEntryUniqueID", uid))

    def delete(self, uid: str) -> None:
        self.fc.call_action(SERVICE, "DeletePhonebookEntryUID",
                            NewPhonebookID=self.book_id, NewPhonebookEntryUniqueID=int(uid))


# ---------------------------------------------------------------- CardDAV side

REPORT = """<?xml version="1.0" encoding="utf-8"?>
<C:addressbook-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">
<D:prop><D:getetag/><C:address-data/></D:prop></C:addressbook-query>"""


class DavSide:
    def __init__(self, user: str, password: str) -> None:
        self.http = requests.Session()
        self.http.auth = (user, password)
        self.items: dict[str, tuple[str, str, vobject.base.Component]] = {}  # uid -> href, etag, vcard

    def load(self) -> dict[str, Card]:
        resp = self.http.request("REPORT", BOOK, data=REPORT, timeout=30,
                                 headers={"Depth": "1", "Content-Type": "application/xml"})
        resp.raise_for_status()
        ns = {"D": "DAV:", "C": "urn:ietf:params:xml:ns:carddav"}
        cards: dict[str, Card] = {}
        self.items = {}
        for r in ET.fromstring(resp.content).findall("D:response", ns):
            href = r.findtext("D:href", namespaces=ns)
            etag = r.findtext(".//D:getetag", namespaces=ns) or ""
            data = r.findtext(".//C:address-data", namespaces=ns)
            if not href or not data:
                continue
            vc = vobject.readOne(data)
            uid = vc.uid.value if hasattr(vc, "uid") else href
            self.items[uid] = (href, etag, vc)
            numbers = [(vcard_to_fb_type(t.params.get("TYPE", [])), t.value)
                       for t in vc.contents.get("tel", []) if t.value.strip()]
            if not numbers:
                continue  # the FRITZ!Box cannot hold a contact without a number; keep it book-only
            emails = [e.value for e in vc.contents.get("email", []) if e.value.strip()]
            name = vc.fn.value if hasattr(vc, "fn") else ""
            cards[uid] = Card(name, numbers, emails)
        return cards

    def write(self, card: Card, uid: str | None) -> str:
        if uid and uid in self.items:
            href, etag, vc = self.items[uid]
            headers = {"If-Match": etag} if etag else {}
        else:
            uid = str(uuid.uuid4())
            href, vc, headers = f"{BOOK}{uid}.vcf", vobject.vCard(), {"If-None-Match": "*"}
            vc.add("uid").value = uid
        for key in ("tel", "email"):
            vc.contents.pop(key, None)
        renamed = not hasattr(vc, "fn") or vc.fn.value != card.name
        if not hasattr(vc, "fn"):
            vc.add("fn")
        vc.fn.value = card.name
        if not hasattr(vc, "n"):
            vc.add("n")
        if renamed:  # phones display N, so a rename must reach it too
            given, _, family = card.name.rpartition(" ")
            vc.n.value = vobject.vcard.Name(family=family, given=given) if given else vobject.vcard.Name(given=family)
        for ntype, number in card.numbers:
            tel = vc.add("tel")
            tel.value = number
            tel.type_paramlist = FB_TO_VCARD.get(ntype, ["VOICE"])
        for mail in card.emails:
            vc.add("email").value = mail
        resp = self.http.put(href if href.startswith("http") else f"http://127.0.0.1:5232{href}",
                             data=vc.serialize().encode(), timeout=30,
                             headers={"Content-Type": "text/vcard; charset=utf-8", **headers})
        resp.raise_for_status()
        return uid

    def delete(self, uid: str) -> None:
        href, etag, _ = self.items[uid]
        url = href if href.startswith("http") else f"http://127.0.0.1:5232{href}"
        self.http.delete(url, timeout=30, headers={"If-Match": etag} if etag else {}).raise_for_status()


# ---------------------------------------------------------------- reconcile

def load_pairs() -> list[dict]:
    if not STATE.exists():
        return []
    pairs = json.loads(STATE.read_text())["pairs"]
    for p in pairs:  # migrate the old single-hash format
        if "hash" in p:
            p["fh"] = p["dh"] = p.pop("hash")
    return pairs


def save_pairs(pairs: list[dict]) -> None:
    """Atomic write, called after every single change so a failed cycle never forgets work."""
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pairs": [p for p in pairs if not p.get("gone")]}))
    tmp.replace(STATE)


def match_unpaired(fcards: dict[str, Card], dcards: dict[str, Card]) -> list[dict]:
    """Link unpaired contacts that already exist on both sides (first run, lost state)."""
    found: list[dict] = []
    by_digest: dict[str, list[str]] = {}
    for did, d in dcards.items():
        by_digest.setdefault(d.digest(), []).append(did)
    for fid, f in list(fcards.items()):
        hits = by_digest.get(f.digest())
        if hits:
            did = hits.pop(0)
            found.append({"fb": fid, "dav": did, "fh": f.digest(), "dh": dcards[did].digest()})
            del fcards[fid], dcards[did]
    # then by name, only where the name is unique on both sides; empty hashes make the
    # address book win on the next reconcile
    def unique(cards: dict[str, Card]) -> dict[str, str]:
        seen: dict[str, list[str]] = {}
        for k, c in cards.items():
            seen.setdefault(c.name.strip().casefold(), []).append(k)
        return {n: ks[0] for n, ks in seen.items() if n and len(ks) == 1}
    fnames, dnames = unique(fcards), unique(dcards)
    for name in fnames.keys() & dnames.keys():
        fid, did = fnames[name], dnames[name]
        found.append({"fb": fid, "dav": did, "fh": "", "dh": ""})
        fcards.pop(fid), dcards.pop(did)
    return found


def sync_once(fb: FritzSide, dav: DavSide) -> None:
    pairs = load_pairs()
    fcards, dcards = fb.load(), dav.load()

    if pairs and (not fcards or not dcards):
        LOG.error("One side returned no contacts while %d are linked; skipping cycle", len(pairs))
        return
    planned_deletes = sum(1 for p in pairs if (p["fb"] in fcards) != (p["dav"] in dcards))
    if planned_deletes > max(2, int(len(pairs) * MAX_DELETE_SHARE)):
        LOG.error("Refusing %d deletions (more than %.0f%% of %d); skipping the whole cycle",
                  planned_deletes, MAX_DELETE_SHARE * 100, len(pairs))
        return

    stats = {"to_fritz": 0, "to_dav": 0, "deleted": 0, "matched": 0}
    for p in list(pairs):
        f, d = fcards.pop(p["fb"], None), dcards.pop(p["dav"], None)
        fh = f.digest() if f else None
        if f is not None and p.get("fh") is None:
            p["fh"] = fh  # first look after we wrote it: adopt what the box actually stored
        if f is None and d is None:
            p["gone"] = True; save_pairs(pairs)
            continue
        if f is None or d is None:
            changed = (d.digest() != p["dh"]) if f is None else (fh != p["fh"])
            if not changed:  # unchanged on the surviving side: propagate the delete
                (dav.delete(p["dav"]) if f is None else fb.delete(p["fb"]))
                stats["deleted"] += 1
                p["gone"] = True
            elif f is None:
                p["fb"], p["fh"], p["dh"] = fb.write(d, None), None, d.digest(); stats["to_fritz"] += 1
            else:
                p["dav"] = dav.write(f, None); p["fh"] = p["dh"] = fh; stats["to_dav"] += 1
            save_pairs(pairs)
            continue
        dh = d.digest()
        if dh != p["dh"] and (fh != dh or fh != p["fh"]):  # address book changed (wins conflicts)
            if fh != dh:
                p["fb"] = fb.write(d, p["fb"]); stats["to_fritz"] += 1
                p["fh"] = None
            else:
                p["fh"] = fh
            p["dh"] = dh
            save_pairs(pairs)
        elif fh != p["fh"]:  # only the box changed
            if fh != dh:
                dav.write(f, p["dav"]); stats["to_dav"] += 1
                p["dh"] = fh
            p["fh"] = fh
            save_pairs(pairs)

    for p in match_unpaired(fcards, dcards):
        pairs.append(p); stats["matched"] += 1; save_pairs(pairs)
    for fid, f in fcards.items():  # new on the FRITZ!Box
        pairs.append({"fb": fid, "dav": dav.write(f, None), "fh": f.digest(), "dh": f.digest()})
        stats["to_dav"] += 1; save_pairs(pairs)
    for did, d in dcards.items():  # new in the address book
        pairs.append({"fb": fb.write(d, None), "dav": did, "fh": None, "dh": d.digest()})
        stats["to_fritz"] += 1; save_pairs(pairs)

    save_pairs(pairs)
    if any(stats.values()):
        LOG.info("Synced: %s (%d linked contacts)", stats, len([p for p in pairs if not p.get("gone")]))


def main() -> None:
    options = json.loads((DATA / "options.json").read_text())
    cfg = options["fritzbox"]
    if not cfg.get("enabled"):
        LOG.info("FRITZ!Box sync disabled")
        return
    interval = int(options.get("sync_interval", 300))
    time.sleep(10)  # let Radicale start
    dav = DavSide("fritzsync", (DATA / "sync_password").read_text().strip())
    failures = 0
    while True:
        try:
            fb = FritzSide(cfg["host"], cfg["username"], cfg["password"], int(cfg["phonebook_id"]))
            sync_once(fb, dav)
            if failures >= ALERT_AFTER:
                notify("dismiss", {"notification_id": NOTIFY_ID})
            failures = 0
        except Exception as err:  # noqa: BLE001 -- a failed cycle must never stop the loop; the next one retries
            LOG.exception("Sync cycle failed")
            failures += 1
            if failures == ALERT_AFTER:
                notify("create", {"notification_id": NOTIFY_ID, "title": "Contacts: FRITZ!Box sync failing",
                                  "message": f"{failures} sync cycles in a row failed. Last error: {err!r}. "
                                             "See the Contacts app log."})
        time.sleep(interval)


ALERT_AFTER = 3
NOTIFY_ID = "contacts_fritzsync"


def notify(action: str, data: dict) -> None:
    """Raise or clear a persistent notification in Home Assistant (best effort)."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    try:
        requests.post(f"http://supervisor/core/api/services/persistent_notification/{action}", json=data,
                      headers={"Authorization": f"Bearer {token}"}, timeout=10).raise_for_status()
    except requests.RequestException:
        LOG.exception("Could not %s the Home Assistant notification", action)


if __name__ == "__main__":
    main()
