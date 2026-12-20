"""Offline tests for fritzsync.sync_once with fake sides."""
import sys, tempfile, types
from pathlib import Path

for mod in ("requests", "vobject", "fritzconnection"):
    m = types.ModuleType(mod); sys.modules[mod] = m
sys.modules["requests"].RequestException = Exception
sys.modules["fritzconnection"].FritzConnection = object
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "radicale_contacts/rootfs/usr/local/lib/contacts"))
import fritzsync as s

s.STATE = Path(tempfile.mkdtemp()) / "state.json"


class Fake:
    def __init__(self, prefix, mangle=lambda c: c):
        self.cards, self.n, self.prefix, self.mangle, self.fail_after = {}, 0, prefix, mangle, None
    def load(self): return {k: s.Card(c.name, list(c.numbers), list(c.emails)) for k, c in self.cards.items()}
    def write(self, card, uid):
        if self.fail_after is not None:
            if self.fail_after == 0: raise RuntimeError("boom")
            self.fail_after -= 1
        if not uid or uid not in self.cards:
            self.n += 1; uid = f"{self.prefix}{self.n}"
        self.cards[uid] = self.mangle(s.Card(card.name, list(card.numbers), list(card.emails))); return uid
    def delete(self, uid): del self.cards[uid]


def C(name, num="+491"): return s.Card(name, [("mobile", num)])
def names(side): return sorted(c.name for c in side.cards.values())
ok = True
def check(label, cond):
    global ok; ok &= cond; print(("PASS " if cond else "FAIL ") + label)

# first run imports, second run idle
fb, dav = Fake("f"), Fake("d")
for i in range(5): fb.cards[f"x{i}"] = C(f"P{i}", f"+49{i}")
s.sync_once(fb, dav); s.sync_once(fb, dav)
check("first run copies to book", names(dav) == names(fb) and len(dav.cards) == 5)

# exception mid-cycle: no duplicates afterwards
for i in range(3): dav.cards[f"new{i}"] = C(f"N{i}", f"+11{i}")
fb.fail_after = 1
try: s.sync_once(fb, dav)
except RuntimeError: pass
fb.fail_after = None
s.sync_once(fb, dav); s.sync_once(fb, dav)
check("no duplicates after failure", len(fb.cards) == 8 and len(dav.cards) == 8)

# guard trip: mass delete in book skips the cycle, nothing re-created
saved = dict(dav.cards)
for k in list(dav.cards)[:5]: del dav.cards[k]
s.sync_once(fb, dav)
check("guard skips cycle", len(fb.cards) == 8 and len(dav.cards) == 3)
dav.cards = saved; s.sync_once(fb, dav)

# lost state: no doubling
s.STATE.unlink(); s.sync_once(fb, dav); s.sync_once(fb, dav)
check("lost state re-matches", len(fb.cards) == 8 and len(dav.cards) == 8)

# box mangles names: book keeps its name
fb.mangle = lambda c: s.Card(c.name[:5], c.numbers, c.emails)
dav.cards["long"] = C("Verylongname Person", "+777")
s.sync_once(fb, dav); s.sync_once(fb, dav); s.sync_once(fb, dav)
check("mangled box name does not overwrite book", dav.cards["long"].name == "Verylongname Person")
fb.mangle = lambda c: c

# box edit flows to the book, book edit flows to the box
fid = next(k for k, c in fb.cards.items() if c.name == "P1")
fb.cards[fid] = C("P1 renamed", "+491"); s.sync_once(fb, dav)
check("box edit reaches book", "P1 renamed" in names(dav))
did = next(k for k, c in dav.cards.items() if c.name == "P2")
dav.cards[did] = C("P2 renamed", "+492"); s.sync_once(fb, dav)
check("book edit reaches box", "P2 renamed" in names(fb))

# single delete propagates
del dav.cards[did]; s.sync_once(fb, dav)
check("book delete reaches box", "P2 renamed" not in names(fb))
s.sync_once(fb, dav)
check("stable after all", len(fb.cards) == len(dav.cards))
sys.exit(0 if ok else 1)
