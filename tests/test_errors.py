import os, sys, tempfile, time
tmp = tempfile.mkdtemp()
os.environ.update(NETHUB_DATA_DIR=tmp, NETHUB_DB=tmp + "/t.db", NETHUB_KEY_FILE=tmp + "/k.key")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from nethub import db, monitor
db.init()
did = db.ex("INSERT INTO devices(name,host,driver,created) VALUES('s','1.1.1.1','demo',0)")
dev = {"id": did, "name": "s"}; st = db.get_settings()
row = lambda e, oper=1: [{"ifindex": 1, "name": "Gi1", "alias": "", "admin": 1, "oper": oper, "speed_mbps": 1000,
    "in_octets": 1000, "out_octets": 1000, "in_errors": e, "out_errors": 0, "in_discards": 0, "out_discards": 0}]
monitor.process_interfaces(dev, row(0), 100.0, st)            # baseline
i, o, e = monitor.process_interfaces(dev, [dict(row(50)[0], in_octets=126000)], 110.0, st)   # +50 errs, 125000B in 10s
assert e == 50, e
assert abs(i - 100000) < 1, i                                  # 125000 B * 8 / 10 s = 100 kbps
ev = db.q("SELECT kind FROM events"); assert [x["kind"] for x in ev] == ["if_errors"], ev
monitor.process_interfaces(dev, row(50, oper=2), 120.0, st)     # link goes down
assert "link_down" in [x["kind"] for x in db.q("SELECT kind FROM events")]
monitor.process_interfaces(dev, row(50, oper=2), 130.0, st)     # no repeat
assert len(db.q("SELECT 1 FROM events WHERE kind='link_down'")) == 1
monitor.process_interfaces(dev, row(0, oper=1), 140.0, st)      # counter reset must not produce huge numbers
assert db.one("SELECT err_delta FROM interfaces")["err_delta"] == 0
print("error/rate/link-event logic PASS")
