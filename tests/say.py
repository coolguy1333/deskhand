#!/usr/bin/python3
"""Send requests to the running assistant as if spoken and print what it did.  tests/say.py "turn chat up" ..."""
import json, os, select, socket, sys, time
SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "voice-control", "daemon.sock")
def say(text, wait=25, quiet_ok=True):
    s = socket.socket(socket.AF_UNIX); s.connect(SOCK)
    s.sendall(b'{"op":"subscribe"}\n'); buf = b""; t0 = time.time(); sent = False; out = None
    while time.time() - t0 < wait:
        if not sent and time.time() - t0 > 0.3:
            s.sendall((json.dumps({"op": "command", "text": text, "via": "typed"}) + "\n").encode()); sent = True
        r, _, _ = select.select([s], [], [], 0.3)
        if r:
            d = s.recv(1 << 20)
            if not d: break
            buf += d
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try: ev = json.loads(line)
                except ValueError: continue
                if sent and ev.get("event") == "history" and ev["entry"]["heard"].startswith(text[:40]):
                    out = ev["entry"]
                if sent and ev.get("event") == "pending" and ev.get("pending"):
                    out = out or {"tool": "(asks)", "args": {}, "say": ev["pending"]["say"], "ok": True, "via": "", "detail": ""}
        if out: break
    s.close(); return out
if __name__ == "__main__":
    for t in sys.argv[1:]:
        t0 = time.time(); h = say(t)
        if not h: print(f"TIMEOUT  {t!r}"); continue
        how = h.get("how") or {}
        print(f"{time.time()-t0:4.1f}s {'ok ' if h['ok'] else 'FAIL'} {t!r}\n       -> {h['tool']} {json.dumps(h['args'])[:90]} | says: {h['say'][:110]!r} | via {h['via']} | {how.get('think','')[:70]} | {'; '.join(how.get('steps',[]))[:140]}")
