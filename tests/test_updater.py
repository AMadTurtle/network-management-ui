"""deploy/nethub-update: signature, version and rollback rules, request-file handling. Uses the NETHUB_UPD_ROOT/NETHUB_UPD_BASE hooks; needs the openssl CLI."""
import json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPD = HERE + "/deploy/nethub-update"
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
def sh(*a, **k): return subprocess.run(a, capture_output=True, **k)

W = tempfile.mkdtemp()
def genkey(name):
    sh("openssl", "genpkey", "-algorithm", "ed25519", "-out", f"{W}/{name}.key")
    return sh("openssl", "pkey", "-in", f"{W}/{name}.key", "-pubout", text=True).stdout
def sign(data_path, key, out):
    r = sh("openssl", "pkeyutl", "-sign", "-inkey", f"{W}/{key}.key", "-rawin", "-in", data_path, "-out", out); assert r.returncode == 0, r.stderr
good_pub, other_pub = genkey("good"), genkey("other")

def installer(version, body="exit 0"):
    return f'#!/usr/bin/env bash\nVERSION="{version}"\n{body}\nexit 0\n__NETHUB_PAYLOAD__\nxx\n'

def world(installed="1.1.0", mode="auto", pub=good_pub):
    root = tempfile.mkdtemp(dir=W); base = tempfile.mkdtemp(dir=W)
    os.makedirs(root + "/etc/nethub"); os.makedirs(root + "/var/lib/nethub"); os.makedirs(root + "/opt/nethub/app/nethub")
    open(root + "/opt/nethub/app/nethub/__init__.py", "w").write(f'__version__ = "{installed}"\n')
    open(root + "/etc/nethub/update.conf", "w").write(f"MODE={mode}\nREPO=a/b\n")
    if pub: open(root + "/etc/nethub/update-signers.pem", "w").write(pub)
    return root, base

def release(base, tag, script, key="good", tamper=False, nosig=False):
    open(base + "/install.sh", "w").write(script)
    sign(base + "/install.sh", key, base + "/install.sh.sig")
    if tamper: open(base + "/install.sh", "a").write("# evil\n")
    assets = [{"name": "install.sh"}] + ([] if nosig else [{"name": "install.sh.sig"}])
    json.dump({"tag_name": tag, "assets": assets}, open(base + "/latest.json", "w"))

def run(root, base, *args):
    env = dict(os.environ, NETHUB_UPD_ROOT=root, NETHUB_UPD_BASE=base)
    r = subprocess.run([sys.executable, UPD, *args], env=env, capture_output=True, text=True)
    st = {}
    try: st = json.load(open(root + "/var/lib/nethub-update/status.json"))
    except (OSError, ValueError): pass
    return r, st

def appver(root): return open(root + "/opt/nethub/app/nethub/__init__.py").read()

# good signature, newer version: applied (fake installer rewrites the version file via its own path env)
root, base = world()
body = f'printf \'__version__ = "1.2.0"\\n\' > "{root}/opt/nethub/app/nethub/__init__.py"'
release(base, "v1.2.0", installer("1.2.0", body))
r, st = run(root, base, "--auto")
check("auto mode applies a correctly signed newer release", r.returncode == 0 and "1.2.0" in appver(root) and st.get("state") == "ok")

# notify mode: detected, never applied
root, base = world(mode="notify"); release(base, "v1.2.0", installer("1.2.0", f'echo hacked > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("notify mode reports but does not install", st.get("available") is True and st.get("signature") == "verified" and not os.path.exists(root + "/marker"))
root, base = world(mode="off"); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("off mode does nothing", not os.path.exists(root + "/marker") and not st.get("latest"))

# tampered, wrong key, no signature, no key pinned
root, base = world(); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'), tamper=True)
r, st = run(root, base, "--auto")
check("tampered installer rejected", st.get("state") == "error" and not os.path.exists(root + "/marker") and "1.1.0" in appver(root))
root, base = world(); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'), key="other")
r, st = run(root, base, "--auto")
check("signature from an unpinned key rejected", st.get("state") == "error" and not os.path.exists(root + "/marker"))
root, base = world(); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'), nosig=True)
r, st = run(root, base, "--auto")
check("release without .sig rejected", st.get("state") == "error" and not os.path.exists(root + "/marker"))
root, base = world(pub=None); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("no pinned key: never applies", st.get("state") == "error" and not os.path.exists(root + "/marker"))
root, base = world(pub=other_pub + good_pub); release(base, "v1.2.0", installer("1.2.0"))
r, st = run(root, base, "--check")
check("any of several pinned keys may sign", st.get("signature") == "verified")

# versions
root, base = world(installed="1.2.0"); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("same version is a no-op", st.get("available") is False and not os.path.exists(root + "/marker"))
root, base = world(installed="1.3.0"); release(base, "v1.2.0", installer("1.2.0", f'echo x > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("downgrade / replay of an old signed release is a no-op", st.get("available") is False and not os.path.exists(root + "/marker"))
root, base = world(); release(base, "v1.9.0", installer("1.1.5", f'echo x > "{root}/marker"'))
r, st = run(root, base, "--auto")
check("embedded version must equal the tag", st.get("state") == "error" and not os.path.exists(root + "/marker"))
root, base = world(); release(base, "latest", installer("1.2.0"))
r, st = run(root, base, "--auto")
check("non vX.Y.Z tag rejected", st.get("state") == "error")

# failing installer rolls back
root, base = world()
body = f'echo broken > "{root}/opt/nethub/app/nethub/__init__.py"; echo boom; exit 3'
release(base, "v1.2.0", installer("1.2.0", body).replace("\nexit 0\n__NETHUB", "\n__NETHUB"))
r, st = run(root, base, "--apply")
check("failing installer: previous app restored, status rolled-back", r.returncode == 1 and "1.1.0" in appver(root) and st.get("state") == "rolled-back")

# request file
root, base = world(mode="notify"); release(base, "v1.2.0", installer("1.2.0"))
rq = root + "/var/lib/nethub/update-request"
open(rq, "w").write("check"); r, st = run(root, base, "--from-request")
check("request 'check' honoured and consumed", st.get("latest") == "1.2.0" and not os.path.exists(rq))
open(rq, "w").write("rm -rf /; apply"); r, st2 = run(root, base, "--from-request")
check("garbage request ignored but consumed", not os.path.exists(rq) and "1.1.0" in appver(root))
open(root + "/target", "w").write("apply"); os.symlink(root + "/target", rq); r, _ = run(root, base, "--from-request")
check("symlinked request refused", "1.1.0" in appver(root))
open(rq, "w").write("apply" * 100); r, _ = run(root, base, "--from-request")
check("oversize request ignored", "1.1.0" in appver(root))
if os.path.lexists(rq): os.unlink(rq)
open(rq, "w").write("apply")
r, st = run(root, base, "--from-request")
check("request 'apply' installs", st.get("state") == "ok")
check("status file is world-readable", oct(os.stat(root + "/var/lib/nethub-update/status.json").st_mode & 0o777) == "0o644")

# rollback command
root, base = world(); os.makedirs(root + "/opt/nethub/app.prev/nethub")
open(root + "/opt/nethub/app.prev/nethub/__init__.py", "w").write('__version__ = "1.0.0"\n')
r, st = run(root, base, "--rollback")
check("--rollback restores app.prev", "1.0.0" in appver(root))
shutil.rmtree(W, ignore_errors=True)
print("FAILURES:", bad); sys.exit(1 if bad else 0)
