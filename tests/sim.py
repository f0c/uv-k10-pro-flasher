#!/usr/bin/env python3
"""The flasher page against a simulated radio: the firmware's own app-pool functions (cut out of
App/apps/app_overlay.c by tools/k10-pool-test) on a 4 MiB flash, behind a stand-in for the
browser's serial port. tests/e2e.js clicks through the page in headless Chrome; e2e_1x.js through
the page for 1.x, against a model of its 64 fixed slots.

  tests/sim.py FIRMWARE_REPO SITE BACKUP_1X.bin     # SITE: tools/release_manifest.py --out
"""
import ctypes, http.server, json, os, shutil, struct, subprocess, sys, tempfile, threading, zlib
sys.dont_write_bytecode = True
if "PART" not in os.environ:                       # three parts at the same time
    sys.exit(max(p.wait() for p in [subprocess.Popen([sys.executable] + sys.argv, env={**os.environ, "PART": k}) for k in "123"]))
HERE = os.path.dirname(os.path.abspath(__file__)); PAGE = os.path.dirname(HERE)
FW, SITE, OLD = map(os.path.abspath, sys.argv[1:4])
src = open(FW + "/tools/k10-pool-test/test.py").read().split("\nn_ok = 0\n")[0]
ns = {"__file__": FW + "/tools/k10-pool-test/test.py"}
exec(compile(src, "pool", "exec"), ns)
flash, sim, ia, L = ns["flash"], ns["Radio"](""), ns["ia"], ns["L"]
v2, log, drop = [True], [], [None]
FIXED = (0x300000, 0x331000)                        # 0x02C5 of firmware 2.0

fwver = [b"v2.0.2"]                                 # what the running slot says

def frame(body, plain):
    if not plain and len(body) & 1: body += b"\0"
    w = body + struct.pack("<H", ia.crc16(body)); w = w if plain else ia.xor(w)
    return b"\xab\xcd" + struct.pack("<H", len(body)) + w + b"\xdc\xba"

def answer(raw):
    # firmware before 2.0.2: a command that fills its last USB packet waits for the next one
    if len(raw) % 64 == 0: log.append("a command of %d bytes: no answer" % len(raw)); return b""
    n = struct.unpack_from("<H", raw, 2)[0]; b = raw[4:4 + n]; plain = struct.unpack_from("<H", b)[0] in (0x02BC, 0x02C3, 0x02C5)
    if not plain: b = ia.xor(b)
    i, ln = struct.unpack_from("<HH", b); d = b[4:4 + ln]
    rep = lambda rid, data: frame(struct.pack("<HH", rid, len(data)) + data, plain)
    if drop[0] is not None:
        drop[0] -= 1
        if drop[0] < 0: return b""
    if i in (0x0514, 0x02BC):
        ver = b"F4HWN v7.0.0".ljust(16, b"\0") + bytes([0, 0, 0, 1 if v2[0] else 0]) + bytes(16)
        return rep(i + 1, ver)
    if i == 0x02C3:
        a, k = struct.unpack_from("<IH", d); return rep(0x02C4, struct.pack("<IHH", a, k, 0) + bytes(flash[a:a + k]))
    if i == 0x02C5:
        log.append(i)
        a, k = struct.unpack_from("<IH", d)
        if not (a + k <= 0x1FF000 or FIXED[0] <= a and a + k <= FIXED[1]): return b""
        ctypes.memmove(ctypes.addressof(flash) + a, d[12:12 + k], k); return rep(0x02C6, d[:4])
    if i == 0x072A: return rep(0x072B, bytes([d[0], 0, 0, 0]))
    if i == 0x0720: return rep(0x0721, bytes([d[0], 0]) + struct.pack("<IHHII16s16s16x", 0x31424D46, 1, 1, 120000, 0, b"K10", fwver[0]))
    if i in (0x0738, 0x073A, 0x073C):                # raw flash, 1.x only here: the page uses 0x02C5 instead when it is not there
        log.append(i); return b""
    if not v2[0] and PART == "3" and (0x0730 <= i <= 0x0737 or i == 0x0760): return slot_1x(i, d, rep)
    if 0x0730 <= i <= 0x0737 or i == 0x0760:
        log.append(i); s = d[0]
        if not v2[0]: log.append("1.x got a pool command")
        if i == 0x0730: st, h = sim.info(s); return rep(0x0731, bytes([s, st]) + h + b"\xff")
        if i == 0x0732: return rep(0x0733, bytes([s, sim.erase(s, d[1])]))
        if i == 0x0734: o, k = struct.unpack_from("<IH", d, 2); return rep(0x0735, bytes([s, sim.write(s, o, d[12:12 + k])]))
        if i == 0x0736: return rep(0x0737, bytes([s, sim.validate(s), 0, 0]))
        if i == 0x0760: o, k = struct.unpack_from("<IH", d, 2); return rep(0x0761, struct.pack("<BBHI", s, 0, k, o) + sim.read(s, o, k))   # App/app/uart.c: size, then offset
    return b""                                      # 0x0738..: not in the K10 build

PART = os.environ["PART"]
def slot_1x(i, d, rep):
    """App commands of firmware 1.3: slot s is the 8 KiB at 0x200000 + 0x2000 s."""
    s = d[0]; b = 0x200000 + 0x2000 * s; assert s < 64
    if i == 0x0730: h = bytes(flash[b:b + 64]); return rep(0x0731, bytes([s, 0 if h[:4] == b"FAP1" else 1]) + h)
    if i == 0x0732: ctypes.memset(ctypes.addressof(flash) + b, 255, 0x2000); return rep(0x0733, bytes([s, 0]))
    if i == 0x0734:
        o, k = struct.unpack_from("<IH", d, 2); assert o + k <= 0x2000, "past the slot"
        for j in range(k): flash[b + o + j] &= d[12 + j]
        return rep(0x0735, bytes([s, 0]))
    if i == 0x0736: return rep(0x0737, bytes([s, 0, 0, 0]))
    if i == 0x0760: o, k = struct.unpack_from("<IH", d, 2); return rep(0x0761, struct.pack("<BBHI", s, 0, k, o) + bytes(flash[b + o:b + o + k]))
    return b""

def check_pool():
    """What the loader checks, for every app; no page used twice. Returns {name: [crc, pages]}."""
    out, own = {}, {}
    for s, (h, pages) in ia.scan(sim).items():
        nm = h[20:36].split(b"\0")[0].decode()
        pic = struct.unpack_from("<H", h, 18)[0] & 0x2000
        assert pages is not None and len(pages) == ia.needs(h), nm
        assert pic or L.launch(s) == 0, nm
        for p in [s] + pages: assert p not in own, (nm, p); own[p] = nm
        data = b"".join(bytes(flash[L.page_base(p):L.page_base(p) + 4096]) for p in pages)
        out[nm] = [zlib.crc32(data), len(pages) + 1]
    return out

result = threading.Event(); failed = [1]
class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def send(self, body, kind="application/octet-stream", code=200):
        self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/1.x.html"):
            page, test = ("1.x.html", "e2e_1x.js") if PART == "3" else ("index.html", "e2e.js")
            if (p == "/") == (PART == "3"): return self.send(b"<title>other page</title>", "text/html")
            js = "".join(f"<script>{open(HERE + '/' + f).read()}</script>" for f in ("serial.js",))
            t = open(PAGE + "/" + page).read().replace("<head>", "<head>" + js, 1).replace("</body>", "<script>" + open(HERE + "/" + test).read() + "</script></body>", 1)
            return self.send(t.encode(), "text/html; charset=utf-8")
        f = OLD if p == "/old.bin" else SITE + p[5:] if p.startswith("/site/") else PAGE + p
        if p == "/flash.bin": return self.send(bytes(flash))
        return self.send(open(f, "rb").read()) if os.path.isfile(f) else self.send(b"", code=404)
    def do_POST(self):
        b = self.rfile.read(int(self.headers["Content-Length"])); p = self.path
        try:
            if p == "/radio": return self.send(answer(b))
            if p == "/print": print(os.environ["PART"], b.decode(), flush=True); return self.send(b"")
            if p == "/pool": return self.send(json.dumps(check_pool()).encode(), "application/json")
            if p == "/log": r = json.dumps(log).encode(); log.clear(); return self.send(r)
            if p == "/v2": v2[0] = b == b"1"; return self.send(b"")
            if p == "/fw": fwver[0] = b; return self.send(b"")
            if p == "/drop": drop[0] = int(b) if b else None; return self.send(b"")
            if p == "/load": ctypes.memmove(flash, open(OLD, "rb").read() if b == b"old" else b, 0x400000); return self.send(b"")
            if p == "/done": failed[0] = int(b); self.send(b""); result.set(); return
        except AssertionError as e: return self.send(("BAD POOL %s" % (e,)).encode(), code=500)
        self.send(b"", code=404)

srv = http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", 0))), H)
url = f"http://127.0.0.1:{srv.server_port}/{'1.x.html?manifest=/site/manifest.json' if PART == '3' else '?manifest=/site/manifest-v2.json'}&part={PART}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
if "NOCHROME" in os.environ: print(url, flush=True)
chrome = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
prof = tempfile.mkdtemp(); proc = None
if os.path.exists(chrome) and "NOCHROME" not in os.environ:
    proc = subprocess.Popen([chrome, "--headless=new", "--no-first-run", "--disable-background-networking", "--user-data-dir=" + prof, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
ok = result.wait(float(os.environ.get("TIMEOUT", 100)))
if proc: proc.terminate(); proc.wait()
shutil.rmtree(prof, ignore_errors=True)
sys.exit("no result from the browser" if not ok else failed[0])
