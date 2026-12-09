/**
 * Mock routes for the dev server (contract v1.4). FIXTURES ONLY, nothing here is measured.
 * Site 1 (site-demo-01) stays in the fixture files. These are two more layouts, deliberately unlike site 1:
 *
 *   site-mall-bay-02   lane x 62, NO crossing_zone, a large handover_zone, critical_access false,
 *                      nodes M_GATE / M_TURN / M_EXIT, edges approach / exit_out / bay_a1..a3 (no "main", no N_IN, J or DEST)
 *   site-junction-05   lane x 24, NO handover_zone, a crossing_zone, critical_access false,
 *                      nodes ARM_N / CENTRE / OUT_S, edges arm_in / arm_out / spur_1..3 / ring_1..3 (no "main"),
 *                      one side route runs out to x 118 so the map frame has to grow
 *
 * The web console must draw both without any site 1 name or number.
 */

export const DEFAULT_SITE_ID = 'site-demo-01';

const rect = (x0, y0, x1, y1) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];

const SITES = [
  {
    id: 'site-mall-bay-02',
    short: 'Mall bay',
    kind: 'service_road',
    laneX: 62,
    site: {
      id: 'site-mall-bay-02',
      name: 'Representative mall loading-bay service road (demo layout, not a real mall)',
      zones: {
        queue_zone: { role: 'spillback', polygon: rect(57, 50, 67, 92), label: 'B  Waiting queue' },
        access_zone: { role: 'blocked_lane', critical_access: false, polygon: rect(57, 38, 67, 50), label: 'L  Service lane' },
        handover_zone: { role: 'handover', never_alerts: true, label: 'H  Loading bay', polygon: rect(69, 40, 80, 62) },
        junction_box: { role: 'junction', polygon: rect(48, 10, 76, 30) },
      },
      stop_line_y: 50,
      road_graph: {
        nodes: {
          M_GATE: { xy: [62, 92] }, M_TURN: { xy: [62, 20] }, M_EXIT: { xy: [62, 2] },
          P_ONE: { xy: [20, 92] }, P_TWO: { xy: [20, 20] },
        },
        edges: [
          { id: 'approach', from: 'M_GATE', to: 'M_TURN', len_m: 72, capacity_veh_min: 18, ped_exposure: null },
          { id: 'exit_out', from: 'M_TURN', to: 'M_EXIT', len_m: 18, capacity_veh_min: 18, ped_exposure: null },
          { id: 'bay_a1', from: 'M_GATE', to: 'P_ONE', len_m: 42, capacity_veh_min: 10, ped_exposure: null },
          { id: 'bay_a2', from: 'P_ONE', to: 'P_TWO', len_m: 72, capacity_veh_min: 10, ped_exposure: null },
          { id: 'bay_a3', from: 'P_TWO', to: 'M_EXIT', len_m: 44, capacity_veh_min: 10, ped_exposure: null },
        ],
      },
    },
    diversion: {
      proposed: { route: 'bay road', nodes: ['M_GATE', 'P_ONE', 'P_TWO', 'M_EXIT'], length_m: 158 },
      rejected: [],
    },
    scenarios: [
      ['R2_normal_flow', 'Normal movement (mall bay)', 120, 'S1_normal_flow'],
      ['R2_stalled_vehicle', 'Stalled vehicle blocks the service lane', 150, 'S2_stalled_vehicle'],
      ['R2_red_light_pause', 'Red-light wait (mall bay)', 120, 'S3_red_light_pause'],
      ['R2_dropoff_pause', 'Long loading-bay stop, allowed', 120, 'S7_handover_long'],
      ['R2_short_blockage', 'Short blockage: vehicles steer around', 150, 'S9_short_blockage'],
      ['R2_stale_or_conflicting_feed', 'Stale camera against roadside sensor', 120, 'S5_stale_conflicting_sensor'],
      ['R2_prolonged_lone_stall', 'Prolonged lone stall, 160 s', 160, 'S2_stalled_vehicle'],
    ],
  },
  {
    id: 'site-junction-05',
    short: 'Junction arm',
    kind: 'signalised_arm',
    laneX: 24,
    site: {
      id: 'site-junction-05',
      name: 'Representative signalised junction arm (demo layout, not a real junction)',
      zones: {
        queue_zone: { role: 'spillback', polygon: rect(19, 52, 29, 98), label: 'B  Spill-back queue' },
        access_zone: { role: 'blocked_lane', critical_access: false, polygon: rect(19, 40, 29, 52), label: 'L  Junction arm lane' },
        crossing_zone: { role: 'crossing', pedestrian: true, polygon: rect(17, 33, 31, 40), label: 'Pedestrian crossing' },
        junction_box: { role: 'junction', polygon: rect(8, 8, 40, 33) },
      },
      stop_line_y: 52,
      road_graph: {
        nodes: {
          ARM_N: { xy: [24, 98] }, CENTRE: { xy: [24, 22] }, OUT_S: { xy: [24, 2] },
          E_ONE: { xy: [118, 98] }, E_TWO: { xy: [118, 22] },
          W_ONE: { xy: [4, 98] }, W_TWO: { xy: [4, 22] },
        },
        edges: [
          { id: 'arm_in', from: 'ARM_N', to: 'CENTRE', len_m: 76, capacity_veh_min: 20, ped_exposure: 'crossing_zone' },
          { id: 'arm_out', from: 'CENTRE', to: 'OUT_S', len_m: 20, capacity_veh_min: 20, ped_exposure: null },
          { id: 'spur_1', from: 'ARM_N', to: 'E_ONE', len_m: 94, capacity_veh_min: 12, ped_exposure: null },
          { id: 'spur_2', from: 'E_ONE', to: 'E_TWO', len_m: 76, capacity_veh_min: 12, ped_exposure: null },
          { id: 'spur_3', from: 'E_TWO', to: 'OUT_S', len_m: 98, capacity_veh_min: 12, ped_exposure: null },
          { id: 'ring_1', from: 'ARM_N', to: 'W_ONE', len_m: 20, capacity_veh_min: 10, ped_exposure: null },
          { id: 'ring_2', from: 'W_ONE', to: 'W_TWO', len_m: 76, capacity_veh_min: 10, ped_exposure: 'school_gate' },
          { id: 'ring_3', from: 'W_TWO', to: 'OUT_S', len_m: 22, capacity_veh_min: 10, ped_exposure: null },
        ],
      },
    },
    diversion: {
      proposed: { route: 'spur', nodes: ['ARM_N', 'E_ONE', 'E_TWO', 'OUT_S'], length_m: 268 },
      // no polyline on purpose: the map has to rebuild the rejected path from the graph and the edge named in the reason
      rejected: [{ route: 'ring', reason: 'ped_exposure on ring_2' }],
    },
    scenarios: [
      ['R5_normal_flow', 'Normal movement (junction arm)', 120, 'S1_normal_flow'],
      ['R5_stalled_vehicle', 'Stalled vehicle blocks the arm', 150, 'S6_diversion_crossing_risk'],
      ['R5_red_light_pause', 'Long red phase, queue spills back', 120, 'S3_red_light_pause'],
      ['R5_dropoff_pause', 'Legitimate stop at the stop line', 120, 'S4_dropoff_pause'],
      ['R5_short_blockage', 'Short blockage: vehicles steer around', 150, 'S9_short_blockage'],
      ['R5_diversion_crossing_risk', 'Diversion rejected because of crossing risk', 180, 'S6_diversion_crossing_risk'],
      ['R5_prolonged_lone_stall', 'Prolonged lone stall, 160 s', 160, 'S2_stalled_vehicle'],
      ['R5_queue_leader_waits', 'Queue leader waits', 120, 'S8_queue_leader_waits'],
    ],
  },
];

const nodesOf = (def) => def.site.road_graph.nodes;

function polyline(def, nodeIds) {
  return nodeIds.map((id) => nodesOf(def)[id].xy);
}

/** Scenario list entries for one route, in the shape GET /api/scenarios serves. `base` is mock-internal. */
export function routeScenarios(def) {
  return def.scenarios.map(([id, title, duration_s, base]) => ({
    id, stage: 6, title, duration_s, demonstrates: `MOCK fixture on ${def.short}. Not measured.`,
    site_id: def.id, site_short: def.short, group: 'transfer', base,
  }));
}

export const ROUTES = SITES.map((d) => ({
  ...d,
  scenarioList: routeScenarios(d),
  criticalAccess: !!(d.site.zones.access_zone && d.site.zones.access_zone.critical_access),
}));

export const routeById = (id) => ROUTES.find((r) => r.id === id) || null;

/** The zone role whose rectangle holds the point, or null (a vehicle off the zones has no zone). */
export function zoneAt(site, x, y) {
  for (const [id, z] of Object.entries(site.zones)) {
    const xs = z.polygon.map((p) => p[0]);
    const ys = z.polygon.map((p) => p[1]);
    if (x >= Math.min(...xs) && x <= Math.max(...xs) && y >= Math.min(...ys) && y <= Math.max(...ys) && id !== 'junction_box') return id;
  }
  return null;
}

/** Site 1 vehicles slide sideways onto this route's lane and take the zone they now stand in. */
export function remapVehicles(def, vehicles) {
  const dx = def.laneX - 43;
  return vehicles.map((v) => {
    // a vehicle that stood in site 1's handover bay stands in this route's bay when it has one, else it stays in the lane
    const wasBay = v.zone === 'handover_zone';
    const bay = def.site.zones.handover_zone;
    let x = v.x + dx;
    let y = v.y;
    if (wasBay) {
      if (bay) { x = (Math.min(...bay.polygon.map((p) => p[0])) + Math.max(...bay.polygon.map((p) => p[0]))) / 2; y = (Math.min(...bay.polygon.map((p) => p[1])) + Math.max(...bay.polygon.map((p) => p[1]))) / 2; } else x = def.laneX;
    }
    return { ...v, x: Math.round(x * 10) / 10, y, zone: zoneAt(def.site, x, y) };
  });
}

/** Incident location, brief, diversion and evidence text rewritten for this route. */
export function remapIncident(def, inc) {
  const dx = def.laneX - 43;
  const out = JSON.parse(JSON.stringify(inc));
  if (out.location) { out.location.x = out.location.x + dx; out.location.zone = zoneAt(def.site, out.location.x, out.location.y) || out.location.zone; }
  const d = def.diversion;
  const turns = d.proposed.nodes.slice(1).map((n, i) => `Go to ${n} (${i + 1} of ${d.proposed.nodes.length - 1})`);
  out.diversion = {
    proposed: { ...d.proposed, polyline: polyline(def, d.proposed.nodes), turns },
    rejected: JSON.parse(JSON.stringify(d.rejected)),
    approved: false,
  };
  out.brief = `MOCK brief for ${def.short}: obstructed access lane at x ${out.location ? out.location.x.toFixed(1) : 'n/a'}, y ${out.location ? out.location.y.toFixed(1) : 'n/a'}. Suggested action: confirm, then divert via the ${d.proposed.route}.`;
  return out;
}

export function marshalFor(def, base, inc) {
  const m = JSON.parse(JSON.stringify(base));
  const d = inc && inc.diversion && inc.diversion.proposed;
  const loc = inc && inc.location;
  if (loc) m.location = { x: loc.x, y: loc.y, zone: loc.zone };
  if (d) {
    m.route = { polyline: d.polyline, turns: d.turns };
    m.stand_points = [
      { x: d.polyline[0][0], y: d.polyline[0][1], label: `Hold traffic at ${d.nodes[0]}` },
      { x: d.polyline[1][0], y: d.polyline[1][1], label: `Wave traffic on at ${d.nodes[1]}` },
    ];
  }
  m.brief = inc && inc.brief ? inc.brief : m.brief;
  return m;
}

// ---------- sites and scenarios API ----------

export function sitesList(site1, site1Scenarios, activeId, defaultId = DEFAULT_SITE_ID) {
  const all = [{
    id: defaultId, name: site1.site.name || 'Site 1', short: 'Hospital A', kind: 'emergency_approach',
    scenario_count: site1Scenarios.length, critical_access: !!(site1.site.zones.access_zone && site1.site.zones.access_zone.critical_access),
  }, ...ROUTES.map((r) => ({ id: r.id, name: r.site.name, short: r.short, kind: r.kind, scenario_count: r.scenarioList.length, critical_access: r.criticalAccess }))];
  return { default: defaultId, active: activeId, sites: all };
}

// ---------- eval fixtures ----------

/** First-run style fixture rows. One route carries a deliberate miss and one false alert so the table shows both. */
function routeEvalRows(def, repeat) {
  return def.scenarioList.map((sc) => {
    const incident = /stalled|prolonged|short_blockage|diversion/.test(sc.id);
    const miss = def.id === 'site-junction-05' && sc.id === 'R5_prolonged_lone_stall';
    const falseAlert = def.id === 'site-junction-05' && sc.id === 'R5_red_light_pause';
    const adv = incident ? (miss ? repeat - 3 : repeat) : (falseAlert ? 2 : 0);
    return {
      id: sc.id, runs: repeat, advisories: adv, expected_advisory: incident,
      detection_latency_s: incident && adv ? { min: 18, mean: 22.5, max: 30 } : null,
      false_advisories: incident ? 0 : adv, unverified_runs: /stale/.test(sc.id) ? repeat : 0,
      pass: incident ? adv === repeat : adv === 0,
    };
  });
}

/** Per-route result. site1Eval is the fixture result for site 1, reused as is with the route fields added. */
export function routeEvalResult(def, site1Eval, repeat) {
  if (!def) return { ...JSON.parse(JSON.stringify(site1Eval)), site_id: DEFAULT_SITE_ID, short: 'Hospital A', kind: 'emergency_approach' };
  const rows = routeEvalRows(def, repeat);
  const incidentRows = rows.filter((r) => r.expected_advisory);
  const detected = incidentRows.reduce((a, r) => a + r.advisories, 0);
  const total = incidentRows.reduce((a, r) => a + r.runs, 0);
  const fa = rows.reduce((a, r) => a + r.false_advisories, 0);
  const normalRuns = rows.filter((r) => !r.expected_advisory).reduce((a, r) => a + r.runs, 0);
  const arm = (label, T, recall, falseAlerts, mean) => ({
    label, ...(T ? { T_s: T } : {}), recall, false_alerts: falseAlerts,
    false_alerts_per_normal_run: normalRuns ? falseAlerts / normalRuns : null, latency_s: { min: mean - 2, mean, max: mean + 2 },
  });
  const r = (v) => Math.round(v * 1e4) / 1e4;
  return {
    repeat, label: 'SYNTHETIC', mock: true, site_id: def.id, short: def.short, kind: def.kind,
    scenarios: rows,
    totals: { precision: r(detected / Math.max(1, detected + fa)), recall: r(detected / Math.max(1, total)), false_advisories: fa, detection_latency_s_mean: 22.5 },
    arms: {
      ujaga: arm('U-Jaga!', null, r(detected / Math.max(1, total)), fa, 22.5),
      zone_timer: arm('Zone timer', def.id === 'site-junction-05' ? 27 : 33, 1, def.id === 'site-junction-05' ? 18 : 8, 31),
      global_timer: arm('Global timer', def.id === 'site-junction-05' ? 33 : 41, 1, def.id === 'site-junction-05' ? 30 : 20, 39),
    },
  };
}

/** The run_routes shape: {sites: {id: result}, summary: [...]}. */
export function routesEval(site1Eval, repeat) {
  const sites = { [DEFAULT_SITE_ID]: routeEvalResult(null, site1Eval, repeat) };
  for (const d of ROUTES) sites[d.id] = routeEvalResult(d, site1Eval, repeat);
  const summary = Object.values(sites).map((res) => ({
    site_id: res.site_id, short: res.short, kind: res.kind, scenarios: res.scenarios.length,
    arms: Object.fromEntries(['ujaga', 'zone_timer', 'global_timer'].map((k) => [k, {
      recall: res.arms[k].recall, false_alerts: res.arms[k].false_alerts,
      false_alerts_per_normal_run: res.arms[k].false_alerts_per_normal_run, ...(res.arms[k].T_s ? { T_s: res.arms[k].T_s } : {}),
    }])),
  }));
  return { label: 'SYNTHETIC', mock: true, repeat, sites, summary };
}
