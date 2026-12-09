// present-script.js: the six beats of the demo. Edit this file to change the story.
//
//   scenario  id sent to POST /api/scenario/start (null = no scenario, the beat only shows the proof)
//   speed     replay speed sent with it
//   say       the sentence the presenter says
//   look      what the audience should look at
//   live(ctx) one line built from the snapshot at run time
//
// Rule: this file contains no result numbers. Every figure on screen comes from the snapshot or the eval
// result through live(); a missing value is shown as "n/a". The wording of `say` must not hard-code a result.

import { isNum, STATE_META, GUARD_TEXT, titleCase } from './format.js';
import { raceModel } from './race.js';

const na = 'n/a';
const sec = (v) => (isNum(v) ? `${v.toFixed(1)} s` : na);
const stage = (snap, id) => (snap && Array.isArray(snap.stages) ? snap.stages.find((x) => x && x.id === id) : null);

export const BEATS = [
  {
    n: 1, id: 'handover', title: 'Handover bay', scenario: 'S7_handover_long', speed: 8,
    say: 'A car stops at the handover bay. That is allowed, so no alert.',
    look: 'The handover bay and the amber WATCH.',
    live: ({ snap, config }) => {
      if (!snap) return 'Waiting for the first snapshot.';
      const still = isNum(config && config.stationary_speed_kmh) ? config.stationary_speed_kmh : null;
      const inBay = (snap.vehicles || []).filter((v) => v.zone === 'handover_zone' && still !== null && isNum(v.speed_kmh) && v.speed_kmh <= still).length;
      const meta = STATE_META[snap.state];
      return `State: ${meta ? meta.title : na}. Stopped in the bay: ${still === null ? na : inBay}. ${snap.guard ? GUARD_TEXT[snap.guard] || titleCase(snap.guard) : 'No guard active.'}`;
    },
  },
  {
    n: 2, id: 'queue', title: 'Queue leader waits', scenario: 'S8_queue_leader_waits', speed: 8,
    say: 'A queue forms behind a waiting car. Still no alert.',
    look: 'The pipeline strip: Verify holds.',
    live: ({ snap }) => {
      if (!snap) return 'Waiting for the first snapshot.';
      const q = snap.approach && isNum(snap.approach.queue_len) ? snap.approach.queue_len : null;
      const v = stage(snap, 'verify');
      return `Queue: ${q === null ? na : q} vehicle(s). Verify: ${v ? `${v.status}. ${v.text}` : na}`;
    },
  },
  {
    n: 3, id: 'stall', title: 'Stalled vehicle', scenario: 'S2_stalled_vehicle', speed: 8,
    say: 'Now a car stalls in the lane. The alert arrives with the evidence and why.',
    look: 'The banner, the urgency factors, and the race bar.',
    live: ({ snap }) => {
      if (!snap) return 'Waiting for the first snapshot.';
      const inc = snap.incident;
      const parts = [];
      parts.push(inc ? `${inc.id}: urgency ${inc.urgency || na}${isNum(inc.score) ? `, score ${inc.score.toFixed(2)}` : ''}${isNum(inc.age_s) ? `, alert age ${Math.round(inc.age_s)} s` : ''}.` : 'No alert yet.');
      const r = raceModel(snap);
      if (r) {
        for (const a of r.arms) parts.push(`${a.label}: ${a.readout}.`);
        if (r.diffs.length) parts.push(r.diffs.join(' '));
      }
      return parts.join(' ');
    },
  },
  {
    n: 4, id: 'diversion', title: 'Safe diversion', scenario: 'S6_diversion_crossing_risk', speed: 8,
    say: 'The shortest detour passes a busy school gate, so it is rejected.',
    look: 'The map: rejected and proposed routes. The action bar steps.',
    live: ({ snap }) => {
      const inc = snap && snap.incident;
      if (!inc) return snap ? 'No incident yet. The routes appear with the alert.' : 'Waiting for the first snapshot.';
      const d = inc.diversion || {};
      const prop = d.proposed ? `Proposed: ${d.proposed.route} route${isNum(d.proposed.length_m) ? `, ${d.proposed.length_m} m` : ''}${d.approved ? ' (approved)' : ''}.` : 'No safe route proposed.';
      const rej = (d.rejected || []).map((r) => `Rejected: ${r.route}, ${r.reason}.`).join(' ');
      return `${prop} ${rej}`.trim();
    },
  },
  {
    n: 5, id: 'feed', title: 'Feed lost', scenario: 'S5_stale_conflicting_sensor', speed: 8,
    say: 'If the camera feed dies, we say so. We never show all-clear on old data.',
    look: 'STALE, then FEED LOST. Never green.',
    live: ({ snap }) => {
      if (!snap) return 'Waiting for the first snapshot.';
      const f = snap.feed;
      const meta = STATE_META[snap.state];
      return `Feed: ${f && f.status ? f.status : na}${f && isNum(f.age_ms) ? `, ${(f.age_ms / 1000).toFixed(1)} s old` : ''}. Banner: ${meta ? meta.title : na}.`;
    },
  },
  {
    n: 6, id: 'proof', title: 'Proof', scenario: null, speed: null,
    say: 'These are scripted scenarios, labelled simulated. Here is the comparison and what we have not tested.',
    look: 'The evaluation table with the arms and the note.',
    live: ({ evalResult, defaultSite }) => {
      // an all-routes result holds one result per route: the proof beat reads the default route's, then the first
      const res = evalResult && evalResult.sites && typeof evalResult.sites === 'object'
        ? evalResult.sites[defaultSite] || Object.values(evalResult.sites)[0] || null
        : evalResult;
      const arms = res && res.arms;
      if (!arms) return evalResult ? 'This eval result has no arms comparison.' : 'No eval result yet.';
      const one = (k) => {
        const a = arms[k];
        if (!a) return null;
        const r = isNum(a.recall) ? a.recall.toFixed(2) : na;
        const fa = isNum(a.false_alerts_per_normal_run) ? a.false_alerts_per_normal_run.toFixed(2) : na;
        return `${a.label || k}: recall ${r}, false alerts per normal run ${fa}, mean latency ${sec(a.latency_s && a.latency_s.mean)}`;
      };
      return ['ujaga', 'zone_timer', 'global_timer'].map(one).filter(Boolean).join('. ') + '.';
    },
  },
];

/** The footer line in presenter mode. Always says what the data is and its tier. */
export function footerText(snap) {
  const label = snap && typeof snap.label === 'string' ? snap.label : null;
  const tier = snap && snap.tier;
  const synthetic = !label || /synthetic/i.test(label) || tier === 'T3';
  const what = synthetic ? 'Simulated data' : titleCase(label.toLowerCase());
  return tier ? `${what}, tier ${tier}` : what;
}
