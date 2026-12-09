"""End-to-end check of the real server: pages, a scenario, the operator action order (409 on illegal steps),
marshal page, eval, ingest, netprobe, upload cap. Starts its own server on a spare port and stops it.
Run from anywhere:  python3 tools/e2e.py   (or ./dev.sh test). Everything it sees is SYNTHETIC."""
import json, os, subprocess, sys, time, urllib.request, urllib.error

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"

def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")

p = subprocess.Popen([sys.executable, "run.py", "--port", str(PORT), "--no-sim", "--beacon-port", "0"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(50):
        try:
            call("GET", "/api/site"); break
        except Exception:
            time.sleep(0.1)
    ok = True
    def check(name, cond, extra=""):
        global ok
        ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name, extra)

    for path in ["/", "/marshal", "/phone", "/app.css", "/js/main.js"]:
        with urllib.request.urlopen(BASE + path, timeout=10) as r:
            check(f"static {path}", r.status == 200)

    s, scs = call("GET", "/api/scenarios")
    s2, site = call("GET", "/api/site")
    expected_regression = len([x for x in json.load(open("sim/scenarios.json"))["scenarios"] if not x.get("heldout")])
    expected_transfer = sum(len(r["scenarios"]) for r in json.load(open("sim/routes.json"))["routes"])
    check("regression scenarios listed (%d, from sim/scenarios.json)" % expected_regression,
          s == 200 and len([x for x in scs if x.get("group", "regression") == "regression"]) == expected_regression)
    check("transfer scenarios listed (%d, from sim/routes.json)" % expected_transfer,
          s == 200 and len([x for x in scs if x.get("group") == "transfer"]) == expected_transfer)

    s, _ = call("POST", "/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 20, "seed": 1})
    check("start S2", s == 200)
    inc = None
    for _ in range(200):
        _, st = call("GET", "/api/state")
        if st["state"] == "INCIDENT" and st.get("incident"):
            inc = st["incident"]; break
        time.sleep(0.1)
    check("reaches INCIDENT", inc is not None, f"urgency={inc and inc['urgency']} label={st['label']}")
    if inc:
        iid = inc["id"]
        s, _ = call("POST", f"/api/incident/{iid}/action", {"action": "approve_diversion"})
        check("approve before confirm -> 409", s == 409)
        for a in ["confirm", "approve_diversion", "dispatch_marshals"]:
            s, _ = call("POST", f"/api/incident/{iid}/action", {"action": a})
            check(f"action {a}", s == 200)
        s, m = call("GET", "/api/marshal")
        check("marshal active after dispatch", s == 200 and m.get("active") is True)
        s, _ = call("POST", f"/api/incident/{iid}/action", {"action": "clear"})
        check("clear", s == 200)

    call("POST", "/api/scenario/stop", {})
    s, _ = call("POST", "/api/netprobe", {"rtt_ms": 12.5, "uplink_mbps": 40, "network_label": "e2e-test"})
    check("netprobe", s == 200)
    s, ev = call("POST", "/api/eval/run", {"repeat": 5})
    check("eval run", s == 200 and all(x["pass"] for x in ev["scenarios"]),
          f"false_advisories={ev['totals']['false_advisories']} label={ev['label']}")
    check("eval arms + note", s == 200 and list(ev["arms"]) == ["ujaga", "zone_timer", "global_timer"] and bool(ev["note"]),
          f"T_L={ev['arms']['zone_timer']['T_s']} T_G={ev['arms']['global_timer']['T_s']}")
    s, _ = call("POST", "/api/netprobe", {"rtt_ms": 12.5, "uplink_mbps": 40, "network_label": "e2e-test",
                                          "upload_p50_ms": 410, "upload_p95_ms": 620, "upload_runs": 20,
                                          "upload_failures": 0, "payload_kb": 3072})
    _, st = call("GET", "/api/state")
    check("netprobe extras in metrics", s == 200 and st["metrics"]["upload_p95_ms"] == 620 and st["tier"] == "T3"
          and st["feed"]["status"] == "ok")
    try:
        req = urllib.request.Request(BASE + "/api/netprobe/upload", data=b"x" * (8 * 1024 * 1024 + 1), method="POST")
        urllib.request.urlopen(req, timeout=20)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check("upload above 8 MB -> 413", code == 413)
    s, _ = call("POST", "/api/ingest", [{"type": "sensor_speed", "ts": time.time(), "sensor_id": "road-1", "speed_kmh": 30}])
    check("ingest accepts live event", s == 200)
    print("ALL PASS" if ok else "SOME FAILED")
finally:
    p.terminate()
    try:
        p.wait(5)
    except Exception:
        p.kill()
