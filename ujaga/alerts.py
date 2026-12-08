"""Alert router: turns engine snapshots into a beacon command (docs/LED_ALERT_WORKFLOW.md).

* `decide(snapshot, previous, policy)` is pure: no clock, no I/O. Time comes from the snapshot's own `ts`
  (engine time: simulated seconds in replay, wall seconds in live mode), so escalation and the flap guard
  mean the same thing at 1x and at 20x replay.
* `AlertRouter` is the small stateful wrapper: dedupe (seq), test override, audit list, optional webhook.

Everything numeric lives in sim/alert_policy.json and is an ASSUMPTION. The router never edits the engine and
never invents facts: the text is built only from numbers the engine reported.
"""
from __future__ import annotations

import copy
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque

from . import config as config_mod

POLICY_PATH = os.path.join(config_mod.REPO_ROOT, "sim", "alert_policy.json")

PATTERNS = ("steady", "pulse_slow", "blink_double", "flash_fast", "alternate", "chase", "blink3_then_steady")
BUZZERS = ("off", "beep_short", "beep_every_10s", "beep_every_2s")
SEVERITIES = ("none", "info", "warning", "medium", "high")
LOW_KEYS = ("NORMAL", "WATCH", "UNVERIFIED")      # the only states the flap guard may replace
NEVER_MARSHAL = ("NORMAL", "WATCH", "UNVERIFIED", "UNSTABLE", "NO_LINK")  # docs/AGENTS_DESIGN.md: never to marshals
REQUIRED_KEYS = ("NORMAL", "WATCH", "UNVERIFIED", "UNSTABLE", "FEED_LOST", "FEED_LOST_INCIDENT", "INCIDENT",
                 "INCIDENT_ESCALATED", "RESPONSE", "CLEARED", "NO_LINK")
HARD_TEXT_CAP = 80
TTL_MIN_MS, TTL_MAX_MS = 1000, 10000

_TEXT_BAD = re.compile(r"[^A-Za-z0-9 .,:;!?()%+/'-]")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


# --------------------------------------------------------------------------- policy
def load_policy(path=None):
    with open(path or POLICY_PATH, "r", encoding="utf-8") as fh:
        return validate_policy(json.load(fh))


def validate_policy(pol):
    """Reject a bad policy up front. A light must never be driven by a half-valid table."""
    if not isinstance(pol, dict) or not isinstance(pol.get("signals"), dict):
        raise ValueError("policy needs a 'signals' object")

    def num(name, lo, hi):
        v = pol.get(name)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError("policy %s must be a number from %s to %s" % (name, lo, hi))

    num("ttl_ms", TTL_MIN_MS, TTL_MAX_MS)
    num("escalate_after_s", 1, 3600)
    num("flap_window_s", 1, 3600)
    num("flap_max_changes", 1, 100)
    num("test_override_s", 1, 60)
    num("max_text_chars", 10, HARD_TEXT_CAP)
    num("severity_high_score", 0, 1)
    for k in REQUIRED_KEYS:
        if k not in pol["signals"]:
            raise ValueError("policy is missing signal %s" % k)
    for k, row in pol["signals"].items():
        if not isinstance(row, dict):
            raise ValueError("signal %s must be an object" % k)
        col = row.get("color")
        if (not isinstance(col, list) or len(col) != 3
                or any(isinstance(c, bool) or not isinstance(c, int) or not 0 <= c <= 255 for c in col)):
            raise ValueError("signal %s: color must be [r, g, b] with 0..255" % k)
        b = row.get("brightness")
        if isinstance(b, bool) or not isinstance(b, int) or not 1 <= b <= 255:
            raise ValueError("signal %s: brightness must be an integer from 1 to 255" % k)
        if row.get("pattern") not in PATTERNS:
            raise ValueError("signal %s: pattern must be one of %s" % (k, ", ".join(PATTERNS)))
        if row.get("buzzer") not in BUZZERS:
            raise ValueError("signal %s: buzzer must be one of %s" % (k, ", ".join(BUZZERS)))
        if row.get("severity") not in SEVERITIES:
            raise ValueError("signal %s: severity must be one of %s" % (k, ", ".join(SEVERITIES)))
        if not isinstance(row.get("text"), str) or not isinstance(row.get("label"), str):
            raise ValueError("signal %s: label and text must be strings" % k)
        for f in ("marshal_facing", "webhook", "test"):
            if not isinstance(row.get(f), bool):
                raise ValueError("signal %s: %s must be true or false" % (k, f))
        if k in NEVER_MARSHAL and (row["marshal_facing"] or row["webhook"]):
            raise ValueError("signal %s must never be marshal-facing (docs/AGENTS_DESIGN.md)" % k)
        if row["webhook"] and not row["marshal_facing"]:
            raise ValueError("signal %s: only marshal-facing signals may use the webhook" % k)
    return pol


# --------------------------------------------------------------------------- text
def sanitise_text(s, cap=HARD_TEXT_CAP):
    """Short plain sentence: ASCII letters, digits and a few marks only; never longer than `cap` (max 80)."""
    cap = max(1, min(int(cap), HARD_TEXT_CAP))
    s = _TEXT_BAD.sub(" ", str(s))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:cap].rstrip()


def _int_fact(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return int(round(v))


def _fill(template, facts):
    """Fill {name} with integer facts only. Returns None if a fact is missing."""
    missing = []

    def sub(m):
        v = facts.get(m.group(1))
        if v is None:
            missing.append(m.group(1))
            return ""
        return str(v)

    out = _PLACEHOLDER.sub(sub, template)
    return None if missing else out


# --------------------------------------------------------------------------- pure decision
def _fresh_state():
    return {"t": None, "base": None, "changes": [], "inc_id": None, "inc_first_t": None,
            "inc_confirmed": False, "dismissed_t": None}


def decide(snapshot, previous, policy):
    """Pure. Returns (decision, new_previous).

    decision: key (policy signal row), state, escalated, severity, text, incident_id, marshal_facing,
    webhook, silence_buzzer, reason.  `previous` is the dict returned by the last call (or None).
    """
    sigs = policy["signals"]
    prev = copy.deepcopy(previous) if previous else _fresh_state()
    snap = snapshot if isinstance(snapshot, dict) else None

    ts = snap.get("ts") if snap else None
    t = float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts == ts else prev["t"]
    if t is None:
        t = 0.0
    if prev["t"] is not None and t < prev["t"] - 1.0:   # engine was reset: forget the old incident and history
        prev = _fresh_state()
    prev["t"] = t

    reason = "state change"
    if snap is None:
        base, reason = "UNVERIFIED", "status unavailable"
        state, feed_status, inc = None, "ok", None
    else:
        state = snap.get("state")
        feed = snap.get("feed") if isinstance(snap.get("feed"), dict) else {}
        feed_status = feed.get("status", "ok")
        inc = snap.get("incident") if isinstance(snap.get("incident"), dict) else None
        inc_open = state in ("INCIDENT", "RESPONSE") or bool(inc and inc.get("state") in ("INCIDENT", "RESPONSE"))
        if feed_status == "lost":
            base = "FEED_LOST_INCIDENT" if inc_open else "FEED_LOST"
        elif state in ("INCIDENT", "RESPONSE", "CLEARED"):
            base = state
        elif state == "UNVERIFIED":
            base = "UNVERIFIED"
        elif feed_status == "stale" and state in ("NORMAL", "WATCH"):
            base, reason = "UNVERIFIED", "feed stale: never NORMAL"
        elif state in ("NORMAL", "WATCH"):
            base = state
        else:
            base, reason = "UNVERIFIED", "unknown state"

    # ---- flap guard: count changes of the base signal inside the window
    if prev["base"] is not None and base != prev["base"]:
        prev["changes"].append(t)
    prev["changes"] = [c for c in prev["changes"] if t - c <= policy["flap_window_s"]]
    prev["base"] = base
    key = base
    if base in LOW_KEYS and len(prev["changes"]) > policy["flap_max_changes"]:
        key, reason = "UNSTABLE", "state changed %d times in %g s" % (len(prev["changes"]), policy["flap_window_s"])

    # ---- incident tracking, escalation, acknowledgement
    inc_id = inc.get("id") if inc and isinstance(inc.get("id"), str) else None
    unconfirmed = bool(inc) and inc.get("state") == "INCIDENT" and not inc.get("confirmed")
    if inc_id and inc_id != prev["inc_id"]:
        prev["inc_id"], prev["inc_first_t"] = inc_id, t
    # operator dismissal: an unconfirmed incident vanished and the engine went back to a quiet state
    if (prev["inc_id"] and not prev["inc_confirmed"] and inc is None and state in ("NORMAL", "WATCH", "UNVERIFIED")
            and base != "FEED_LOST"):
        prev["dismissed_t"] = t
    if inc is None and state not in ("INCIDENT", "RESPONSE"):
        prev["inc_id"], prev["inc_first_t"], prev["inc_confirmed"] = None, None, False
    elif inc:
        prev["inc_confirmed"] = bool(inc.get("confirmed")) or inc.get("state") in ("RESPONSE", "CLEARED")

    escalated = False
    elapsed = None
    facts = {}
    if inc:
        cond = inc.get("conditions") if isinstance(inc.get("conditions"), dict) else {}
        facts["dwell_s"] = _int_fact(cond.get("dwell_s"))
        facts["queue_len"] = _int_fact(cond.get("queue_len"))
    if key == "INCIDENT" and unconfirmed:
        first = prev["inc_first_t"] if prev["inc_first_t"] is not None else t
        elapsed = t - first
        age = _int_fact(inc.get("age_s"))
        if age is not None:
            elapsed = max(elapsed, age)
        if elapsed >= policy["escalate_after_s"]:
            key, escalated, reason = "INCIDENT_ESCALATED", True, "unacknowledged %d s" % int(elapsed)
            facts["elapsed_s"] = _int_fact(elapsed)
    elif key == "FEED_LOST_INCIDENT":
        escalated, reason = True, "feed lost while an incident is open"

    row = sigs[key]
    # ---- text from engine facts only
    tpl = row["text"]
    if key == "INCIDENT" and inc and inc.get("confirmed") and row.get("text_confirmed"):
        tpl = row["text_confirmed"]
    text = _fill(tpl, facts)
    if text is None:
        text = row.get("text_fallback") or row["label"]
    text = sanitise_text(text, policy["max_text_chars"])

    severity = row["severity"]
    if key == "INCIDENT":
        score = inc.get("score") if inc else None
        if isinstance(score, (int, float)) and not isinstance(score, bool) and score >= policy["severity_high_score"]:
            severity = "high"
    silence = bool(escalated and prev["dismissed_t"] is not None
                   and t - prev["dismissed_t"] < policy["cooldown"]["dismiss_silence_buzzer_s"])

    decision = {"key": key, "state": "FEED_LOST" if key.startswith("FEED_LOST") else
                ("INCIDENT" if key.startswith("INCIDENT") else key),
                "escalated": escalated, "severity": severity, "text": text, "incident_id": inc_id,
                "marshal_facing": row["marshal_facing"], "webhook": row["webhook"],
                "silence_buzzer": silence, "reason": reason}
    return decision, prev


def build_command(policy, decision, seq, now, test=False):
    """The JSON contract between server and light (docs/LED_ALERT_WORKFLOW.md)."""
    row = policy["signals"][decision["key"]]
    buzzer = "off" if decision.get("silence_buzzer") else row["buzzer"]
    cmd = {"seq": seq, "state": decision["state"], "severity": decision["severity"], "pattern": row["pattern"],
           "color": list(row["color"]), "brightness": row["brightness"], "buzzer": buzzer,
           "escalated": bool(decision["escalated"]), "text": decision["text"],
           "server_time": round(now, 3), "ttl_ms": int(policy["ttl_ms"])}
    if test:
        cmd["test"] = True
    return cmd


# --------------------------------------------------------------------------- router
class AlertRouter:
    """Stateful wrapper: dedupe, test override, audit trail, optional webhook. Thread safe."""

    def __init__(self, snapshot_provider, policy=None, clock=time.time, webhook_url=None, poll_s=0.25,
                 min_refresh_s=0.1, warn=None):
        self._provider = snapshot_provider
        self._policy = validate_policy(policy if policy is not None else load_policy())
        self._clock = clock
        self._poll_s = poll_s
        self._min_refresh_s = min_refresh_s
        self._lock = threading.RLock()
        self._prev = None
        self._seq = 0
        self._seq_key = None
        self._cmd = None
        self._decision = None
        self._last_update = None
        self._test = None            # (key, until)
        self._audit = deque(maxlen=int(self._policy["dedupe"].get("audit_size", 100)))
        self._thread = None
        self._stop = threading.Event()
        self.last_error = None
        # webhook (off unless a URL is given)
        self._warn_fn = warn or self._stderr_warn
        self._last_warn = None
        self._hook_last = {}
        self._hook_q = None
        self._hook_thread = None
        self._webhook_url = None
        if webhook_url:
            if not re.match(r"^https?://[^\s]+$", webhook_url):
                raise ValueError("webhook URL must start with http:// or https://")
            self._webhook_url = webhook_url
            self._hook_q = queue.Queue(maxsize=8)

    # ---- public
    @property
    def policy(self):
        return copy.deepcopy(self._policy)

    @property
    def webhook_enabled(self):
        return self._webhook_url is not None

    def test_states(self):
        return [k for k, r in self._policy["signals"].items() if r["test"] and not r.get("beacon_only")]

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="ujaga-alerts")
            self._thread.start()

    def stop(self):
        with self._lock:
            t, self._thread = self._thread, None
            self._stop.set()
            hq, ht = self._hook_q, self._hook_thread
            self._hook_thread = None
        if t and t is not threading.current_thread():
            t.join(timeout=2.0)
        if hq is not None and ht is not None:
            try:
                hq.put_nowait(None)
            except queue.Full:
                pass

    def update(self):
        """Take one snapshot and recompute the command. Never raises."""
        try:
            snap = self._provider()
            self.last_error = None
        except Exception as e:  # noqa: BLE001 - a broken provider must show as unverified, not crash the router
            snap = None
            self.last_error = repr(e)
        with self._lock:
            now = self._clock()
            decision, self._prev = decide(snap, self._prev, self._policy)
            self._decision = decision
            self._last_update = now
            key, test = decision["key"], False
            expired = False
            if self._test is not None:
                if now >= self._test[1]:
                    self._test, expired = None, True
                else:
                    key, test = self._test[0], True
            shown = decision
            if test:
                shown = self._test_decision(key)
            seq_key = (key, shown["escalated"], shown["severity"], shown["incident_id"], test, shown["silence_buzzer"])
            if seq_key != self._seq_key:
                self._seq += 1
                self._seq_key = seq_key
                new = True
            else:
                new = False
            self._cmd = build_command(self._policy, shown, self._seq, now, test)
            if new:
                self._record(self._cmd, "test override" if test else ("test expired: " + shown["reason"] if expired
                                                                      else shown["reason"]), now)
                if not test:
                    self._notify(key, shown, self._cmd, now)
            return dict(self._cmd)

    def command(self):
        """The current beacon command. Refreshes first if the last snapshot is older than min_refresh_s."""
        with self._lock:
            now = self._clock()
            if self._cmd is None or self._last_update is None or now - self._last_update >= self._min_refresh_s \
                    or now < self._last_update:
                self.update()
            return dict(self._cmd, server_time=round(self._clock(), 3))

    def set_test(self, state, duration_s=None):
        """Force a pattern for a few seconds (physical light check). Returns the command now showing."""
        row = self._policy["signals"].get(state)
        if row is None or not row["test"] or row.get("beacon_only"):
            raise ValueError("state must be one of %s" % ", ".join(self.test_states()))
        dur = self._policy["test_override_s"] if duration_s is None else float(duration_s)
        dur = max(0.5, min(dur, 60.0))
        with self._lock:
            self._test = (state, self._clock() + dur)
            return self.update()

    def audit(self):
        with self._lock:
            return [dict(a) for a in self._audit]

    # ---- internals
    def _test_decision(self, key):
        row = self._policy["signals"][key]
        text = sanitise_text("TEST: " + row["label"], self._policy["max_text_chars"])
        return {"key": key, "state": "FEED_LOST" if key.startswith("FEED_LOST") else
                ("INCIDENT" if key.startswith("INCIDENT") else key),
                "escalated": bool(row.get("escalated")), "severity": row["severity"], "text": text,
                "incident_id": None, "marshal_facing": row["marshal_facing"], "webhook": False,
                "silence_buzzer": False, "reason": "test override"}

    def _record(self, cmd, reason, now):
        self._audit.append({"t": round(now, 3), "seq": cmd["seq"], "state": cmd["state"], "pattern": cmd["pattern"],
                            "color": cmd["color"], "buzzer": cmd["buzzer"], "escalated": cmd["escalated"],
                            "severity": cmd["severity"], "text": cmd["text"], "reason": reason})

    def _run(self, stop):
        while not stop.wait(self._poll_s):
            self.update()

    # ---- webhook (optional, never blocks the router)
    def _notify(self, key, decision, cmd, now):
        if self._webhook_url is None or not decision["webhook"] or not decision["marshal_facing"]:
            return
        gap = self._policy["dedupe"]["webhook_min_interval_s"]
        last = self._hook_last.get(key)
        if last is not None and 0 <= now - last < gap:
            return
        self._hook_last[key] = now
        try:
            self._hook_q.put_nowait(json.dumps(cmd, separators=(",", ":")).encode("utf-8"))
        except queue.Full:
            return
        if self._hook_thread is None or not self._hook_thread.is_alive():
            self._hook_thread = threading.Thread(target=self._hook_loop, args=(self._hook_q,), daemon=True,
                                                 name="ujaga-alert-webhook")
            self._hook_thread.start()

    def _hook_loop(self, q):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        while True:
            body = q.get()
            if body is None:
                return
            try:
                req = urllib.request.Request(self._webhook_url, data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
                with opener.open(req, timeout=2.0) as r:
                    r.read(1024)
            except Exception as e:  # noqa: BLE001 - any failure is only a warning
                self._warn_once("alert webhook failed (%s)" % type(e).__name__)

    def _warn_once(self, msg):
        now = self._clock()
        with self._lock:
            if self._last_warn is not None and 0 <= now - self._last_warn < 60.0:
                return
            self._last_warn = now
        try:
            self._warn_fn(msg)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _stderr_warn(msg):
        sys.stderr.write("[ujaga] %s\n" % msg)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
