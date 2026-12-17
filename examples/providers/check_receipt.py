"""A synthetic test of duplicate cleanup receipts on a single-slot worker."""

import sqlite3

db = sqlite3.connect(":memory:")
db.execute("create table slots (id integer primary key, owner text)")
db.execute("insert into slots values(1, 'first')")
release = "update slots set owner = null where id = 1 and owner = ?"
assert db.execute(release, ("first",)).rowcount == 1
db.execute("update slots set owner = 'second' where id = 1 and owner is null")
for _ in range(2):
    assert db.execute(release, ("first",)).rowcount == 0
assert db.execute("select owner from slots").fetchone() == ("second",)
