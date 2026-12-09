#!/usr/bin/env node
// Tests for the v1.4 route support in the console: map.js, the route picker, the grouped scenario list and the
// per-route eval table. A tiny fake DOM stands in for the browser, so no server and no browser are needed.
//   node web/dev/routes.test.mjs        check.mjs imports this file and reads `failures`.

import fs from 'node:fs';
import { pathToFileURL } from 'node:url';

export let failures = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'}  routes: ${msg}`); if (!cond) failures++; };

// ---------- a minimal fake DOM (just what format.js, map.js and panels.js touch) ----------

class FakeNode {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.kids = []; this.style = {}; this.dataset = {}; this.parent = null; this.__text = null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  toggleAttribute(k, force) { if (force === undefined ? !(k in this.attrs) : force) this.attrs[k] = ''; else delete this.attrs[k]; return k in this.attrs; }
  append(...cs) { for (const c of cs) { const n = typeof c === 'string' ? Object.assign(new FakeNode('#text'), { __text: c }) : c; n.parent = this; this.kids.push(n); } }
  appendChild(c) { this.append(c); return c; }
  prepend(c) { c.parent = this; this.kids.unshift(c); }
  removeChild(c) { this.kids = this.kids.filter((k) => k !== c); return c; }
  remove() { if (this.parent) this.parent.removeChild(this); }
  addEventListener() {}
  get firstChild() { return this.kids[0] || null; }
  get children() { return this.kids; }
  get hidden() { return 'hidden' in this.attrs; }
  set hidden(v) { this.toggleAttribute('hidden', !!v); }
  get textContent() { return this.__text !== null ? this.__text : this.kids.map((k) => k.textContent).join(''); }
  set textContent(v) { this.kids = []; this.__text = null; if (v !== '' && v !== null && v !== undefined) this.append(String(v)); }
  querySelector(sel) { const id = /^#(.+)$/.exec(sel); return id ? findAll(this, (n) => n.attrs.id === id[1])[0] || null : null; }
  querySelectorAll() { return []; }
}
function findAll(node, pred, out = []) {
  if (pred(node)) out.push(node);
  for (const k of node.kids) findAll(k, pred, out);
  return out;
}
const hasClass = (n, c) => (n.attrs.class || '').split(/\s+/).includes(c);

const registry = {};
globalThis.Node = FakeNode;
globalThis.document = {
  createElement: (t) => new FakeNode(t),
  createElementNS: (ns, t) => new FakeNode(t),
  createTextNode: (t) => Object.assign(new FakeNode('#text'), { __text: String(t) }),
  createDocumentFragment: () => new FakeNode('#frag'),
  getElementById: (id) => { if (!registry[id]) { registry[id] = new FakeNode('div'); registry[id].attrs.id = id; } return registry[id]; },
  activeElement: null,
};

const M = await import(new URL('../js/map.js', import.meta.url));
const P = await import(new URL('../js/panels.js', import.meta.url));
const RT = await import(new URL('./mock-routes.mjs', import.meta.url));
const SITE1 = JSON.parse(fs.readFileSync(new URL('./fixtures/site.json', import.meta.url), 'utf8'));
const ROUTE2 = RT.routeById('site-mall-bay-02');
const ROUTE3 = RT.routeById('site-junction-05');

// ---------- the fixtures really are unlike site 1 (otherwise the checks below prove nothing) ----------

{
  const names = (d) => [...Object.keys(d.site.road_graph.nodes), ...d.site.road_graph.edges.map((e) => e.id)];
  ok(!ROUTE2.site.zones.crossing_zone && !!ROUTE2.site.zones.handover_zone, 'fixture route 2 has no crossing_zone but a handover_zone');
  ok(!ROUTE3.site.zones.handover_zone && !!ROUTE3.site.zones.crossing_zone, 'fixture route 3 has no handover_zone but a crossing_zone');
  ok([ROUTE2, ROUTE3].every((d) => !names(d).some((n) => ['N_IN', 'J', 'DEST', 'main'].includes(n))), 'fixture routes use none of the names N_IN, J, DEST, main');
  ok(ROUTE2.laneX !== 43 && ROUTE3.laneX !== 43 && ROUTE2.laneX !== ROUTE3.laneX, 'fixture routes use their own lane x');
}

// ---------- map.js ----------

ok(M.mainEdgeOf(SITE1.site).id === 'main', 'mainEdgeOf: site 1 keeps its edge "main"');
ok(M.mainEdgeOf(ROUTE2.site).id === 'approach', 'mainEdgeOf: route 2 has no "main", the lane edge "approach" is found from the graph');
ok(M.mainEdgeOf(ROUTE3.site).id === 'arm_in', 'mainEdgeOf: route 3 finds "arm_in"');
ok(M.mainEdgeOf({}) === null && M.mainEdgeOf({ road_graph: { nodes: {}, edges: [] } }) === null, 'mainEdgeOf: no graph or no edges gives null, not an exception');
ok(JSON.stringify(M.viewFor(SITE1.site)) === JSON.stringify(M.VIEW), 'viewFor: site 1 keeps the default frame exactly');
ok(M.viewFor(ROUTE3.site).w > M.VIEW.w, `viewFor: a route that draws out to x 118 widens the frame (${M.viewFor(ROUTE3.site).w} against ${M.VIEW.w})`);

const polys = (svg) => findAll(svg, (n) => n.tag === 'polygon' && hasClass(n, 'zone'));
const zonesDrawn = (svg) => polys(svg).map((n) => n.attrs['data-zone']).sort().join();
const zonesOf = (site) => Object.keys(site.zones).sort().join();

function incidentSnap(def, withDiversion = true) {
  const z = def.site.zones.access_zone;
  const xs = z.polygon.map((p) => p[0]); const ys = z.polygon.map((p) => p[1]);
  const loc = { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: (Math.min(...ys) + Math.max(...ys)) / 2 };
  const d = def.diversion;
  return {
    state: 'INCIDENT', label: 'SYNTHETIC', guard: null, approach: { queue_len: 3 },
    vehicles: [{ track_id: 1, x: loc.x, y: loc.y, speed_kmh: 0, zone: 'access_zone' }, { track_id: 2, x: loc.x, y: loc.y + 8, speed_kmh: 20, zone: 'queue_zone' }],
    incident: { id: 'INC-9', location: loc, diversion: withDiversion ? { proposed: { route: d.proposed.route, nodes: d.proposed.nodes, length_m: d.proposed.length_m }, rejected: d.rejected, approved: false } : null },
  };
}

{
  const svg = new FakeNode('svg');
  const map = M.createMap(svg);
  let threw = null;
  try {
    map.setSite(SITE1.site, SITE1.config);
    ok(zonesDrawn(svg) === zonesOf(SITE1.site), 'map: site 1 draws every zone it has');
    map.setSite(ROUTE2.site, SITE1.config);
    ok(zonesDrawn(svg) === zonesOf(ROUTE2.site) && !zonesDrawn(svg).includes('crossing_zone'), 'map: switching to route 2 redraws its zones and no crossing_zone appears');
    ok(findAll(svg, (n) => n.attrs['data-main'] === '1').map((n) => n.attrs['data-edge']).join() === 'approach', 'map: route 2 marks its own approach edge as the main road');
    map.update(incidentSnap(ROUTE2));
    ok(findAll(svg, (n) => n.tag === 'polyline' && hasClass(n, 'div-proposed')).length === 1, 'map: route 2 draws the proposed diversion from node ids alone');
    ok(findAll(svg, (n) => n.tag === 'line' && hasClass(n, 'blocked-road')).length === 1, 'map: the blocked-lane overlay follows route 2 approach edge');
    map.setSite(ROUTE3.site, SITE1.config);
    ok(zonesDrawn(svg) === zonesOf(ROUTE3.site) && !zonesDrawn(svg).includes('handover_zone'), 'map: switching to route 3 redraws its zones and no handover_zone appears');
    ok(svg.attrs.viewBox.split(' ').map(Number)[2] > M.VIEW.w, 'map: route 3 gets a wider view box');
    map.update(incidentSnap(ROUTE3));
    const rej = findAll(svg, (n) => n.tag === 'polyline' && hasClass(n, 'div-rejected'));
    ok(rej.length === 1 && rej[0].attrs.points.split(' ').length === 4, 'map: route 3 rejected path is rebuilt from the graph and the edge in the reason (ring_1 to ring_3, four points)');
    const stop = findAll(svg, (n) => n.tag === 'line' && hasClass(n, 'stop-line'));
    ok(stop.length === 1 && Number(stop[0].attrs.x1) < 24 && Number(stop[0].attrs.x2) > 24, 'map: the stop line sits over route 3 lane, not over site 1 lane (x 38 to 48)');
    // a site stripped of every optional zone, and of the access zone itself
    const bare = { id: 'bare', zones: { queue_zone: ROUTE3.site.zones.queue_zone }, stop_line_y: 52, road_graph: ROUTE3.site.road_graph };
    map.setSite(bare, SITE1.config);
    map.update({ ...incidentSnap(ROUTE3), vehicles: [{ track_id: 1, x: 24, y: 60, speed_kmh: 0, zone: 'queue_zone' }] });
    ok(zonesDrawn(svg) === 'queue_zone', 'map: a site with only a queue zone draws and takes an incident snapshot without throwing');
    map.setSite({ id: 'empty' }, {});
    map.update({ state: 'NORMAL', vehicles: [] });
    map.setSite({ id: 'nogeom', zones: { access_zone: { polygon: [[1, 2]] } }, road_graph: { nodes: { A: { xy: [1, 1] } }, edges: [{ id: 'x', from: 'A', to: 'MISSING' }] } }, {});
    map.update({ state: 'INCIDENT', incident: { id: 'I', diversion: { rejected: [{ route: 'q', reason: 'ped_exposure on x' }] } }, vehicles: [] });
    ok(true, 'map: a site with no zones, a bad polygon or an edge to a missing node does not throw');
  } catch (e) {
    threw = e;
  }
  ok(!threw, `map: no exception while switching across three layouts${threw ? ' (' + threw.stack + ')' : ''}`);
}

// ---------- panels.js: the route picker and the grouped scenario list ----------

const SCEN = [
  { id: 'S1_normal_flow', title: 'Normal movement', site_id: 'site-demo-01', site_short: 'Hospital A', group: 'regression' },
  { id: 'S9_short_blockage', title: 'Short blockage', site_id: 'site-demo-01', site_short: 'Hospital A', group: 'heldout' },
  { id: 'H1_borderline_stall_35s', title: 'Borderline stall', site_id: 'site-demo-01', site_short: 'Hospital A', group: 'heldout' },
  { id: 'R2_normal_flow', title: 'Normal (mall)', site_id: 'site-mall-bay-02', site_short: 'Mall bay', group: 'transfer' },
  { id: 'R2_stalled_vehicle', title: 'Stalled (mall)', site_id: 'site-mall-bay-02', site_short: 'Mall bay', group: 'transfer' },
];
{
  for (const id of ['scenario', 'ctl-why', 'route', 'route-field', 'route-why']) document.getElementById(id);
  const sel = document.getElementById('scenario');
  const shown = P.renderScenarioList(SCEN, null, 'site-demo-01');
  const groups = sel.kids.filter((k) => k.tag === 'optgroup').map((g) => g.attrs.label);
  ok(shown.length === 3 && groups.join('|') === 'Regression \u00B7 SYNTHETIC|Held-out \u00B7 SYNTHETIC', `scenario list: route 1 shows its 3 scenarios in groups "${groups.join('", "')}"`);
  ok(findAll(sel, (n) => n.tag === 'option').every((o) => !/^R\d/.test(o.attrs.value)), 'scenario list: no other route\'s scenario is listed under route 1');
  P.renderScenarioList(SCEN, null, 'site-mall-bay-02');
  const g2 = sel.kids.filter((k) => k.tag === 'optgroup').map((g) => g.attrs.label);
  ok(g2.join('|') === 'Transfer \u00B7 SYNTHETIC' && findAll(sel, (n) => n.tag === 'option').length === 2, `scenario list: switching to the mall route filters to its 2 transfer scenarios (${g2.join(', ')})`);
  P.renderScenarioList(SCEN.map(({ group, site_id, site_short, ...x }) => x), null, null);
  ok(sel.kids.every((k) => k.tag === 'option') && sel.kids.length === 5, 'scenario list: an older server (no group, no site_id) gets one plain list');
  const empty = P.renderScenarioList(SCEN, null, 'site-nowhere');
  ok(empty.length === 0 && sel.kids.length === 1 && /No scenarios on this route/.test(sel.kids[0].textContent), 'scenario list: a route with no scenarios says so (empty state)');

  const rsel = document.getElementById('route');
  const sites = RT.sitesList(SITE1, SCEN.slice(0, 3), 'site-demo-01').sites;
  P.renderRouteList(sites, 'site-mall-bay-02', { mode: 'ok' });
  const ropts = findAll(rsel, (n) => n.tag === 'option');
  ok(ropts.length === 3 && ropts[1].textContent.startsWith('Mall bay') && /\d+ scenarios/.test(ropts[1].textContent) && rsel.value === 'site-mall-bay-02' && !rsel.disabled, `route picker: one option per route with the API's short name and count ("${ropts.map((o) => o.textContent).join('", "')}")`);
  P.renderRouteList(sites, 'site-demo-01', { mode: 'ok', disabled: true });
  ok(rsel.disabled === true, 'route picker: disabled while a request is in flight');
  P.renderRouteList(null, null, { mode: 'loading' });
  ok(rsel.disabled && /Loading/.test(rsel.kids[0].textContent), 'route picker: loading state');
  P.renderRouteList([], null, { mode: 'ok' });
  ok(rsel.disabled && /No routes/.test(rsel.kids[0].textContent), 'route picker: empty state');
  P.renderRouteList(null, null, { mode: 'error', message: 'HTTP 500' });
  ok(rsel.disabled && rsel.attrs['aria-invalid'] === 'true' && /HTTP 500/.test(document.getElementById('route-why').textContent), 'route picker: error state sets aria-invalid and says why');
  P.renderRouteList(null, null, { mode: 'unsupported' });
  ok(document.getElementById('route-field').hidden === true, 'route picker: hidden on a server without /api/sites');
  P.renderRouteList(sites.slice(0, 1), 'site-demo-01', { mode: 'ok' });
  ok(rsel.disabled === true && /Only one route/.test(document.getElementById('route-why').textContent), 'route picker: a single route is shown but not selectable');
}

// ---------- panels.js: the eval panel ----------

const site1Eval = JSON.parse(fs.readFileSync(new URL('./fixtures/eval.json', import.meta.url), 'utf8'));
const textOf = (n) => n.textContent;
{
  const all = RT.routesEval(site1Eval, 10);
  const rows = P.routeSummaryRows(all);
  ok(rows.length === 3 && rows.map((r) => r.short).join() === 'Hospital A,Mall bay,Junction arm', `eval summary rows: one per route, short names from the API (${rows.map((r) => r.short).join(', ')})`);
  ok(rows.every((r) => typeof r.scenarios === 'number') && rows[1].scenarios === ROUTE2.scenarioList.length, 'eval summary rows: scenario counts come from the API, not from the page');
  ok(rows[2].zone_timer && rows[2].zone_timer.T_s === all.summary[2].arms.zone_timer.T_s, 'eval summary rows: timer values are passed through unchanged');
  // degrade: no summary list, entries without arms, bare sites
  const noSummary = { label: 'SYNTHETIC', repeat: 10, sites: { a: { short: 'A', scenarios: [{ id: 'x' }], arms: { ujaga: { recall: 1, false_alerts: 0 } } }, b: {} } };
  const dr = P.routeSummaryRows(noSummary);
  ok(dr.length === 2 && dr[0].short === 'A' && dr[0].scenarios === 1 && dr[0].ujaga.recall === 1 && dr[1].scenarios === null && dr[1].ujaga === undefined, 'eval summary rows: without result.summary the rows come from result.sites, and a missing value stays missing');
  ok(P.routeSummaryRows(null).length === 0 && P.routeSummaryRows({}).length === 0 && P.routeSummaryRows({ summary: ['x', null, 3] }).length === 0, 'eval summary rows: junk input gives no rows and no exception');

  for (const id of ['eval-body', 'btn-eval', 'btn-eval-all', 'eval-run-label', 'btn-eval-text', 'btn-eval-all-text', 'eval-why']) document.getElementById(id);
  const body = document.getElementById('eval-body');
  P.renderEval(all, { connected: true, routes: true, routeShort: 'Mall bay', defaultSite: 'site-demo-01' });
  const t = textOf(body);
  const rt = findAll(body, (n) => n.tag === 'table' && hasClass(n, 'routes-table'))[0];
  const trs = rt ? findAll(rt, (n) => n.tag === 'tr') : [];
  ok(rt && trs.length === 1 + rows.length, `eval panel: all-routes result shows a summary table with one row per route (${trs.length - 1} rows)`);
  ok(t.includes(P.FREEZE_NOTE) && P.FREEZE_NOTE === 'Thresholds frozen on Hospital A. Other routes are a transfer test on synthetic layouts. Not accuracy on real roads.', 'eval panel: the freeze note is shown with the exact wording');
  ok(!/NaN|undefined|null/.test(t), 'eval panel: no NaN, undefined or null leaks into the text');
  ok(findAll(body, (n) => n.tag === 'details').length === 3, 'eval panel: each route has its own scenario-detail disclosure');
  ok(/MOCK FIXTURE/.test(t) && /SYNTHETIC/.test(t), 'eval panel: a mock result says MOCK FIXTURE and SYNTHETIC');
  ok(document.getElementById('btn-eval-all').hidden === false && /This route \(Mall bay\)/.test(textOf(document.getElementById('btn-eval-text'))) && textOf(document.getElementById('btn-eval-all-text')) === 'All routes', 'eval panel: "This route (Mall bay)" and "All routes" buttons');
  P.renderEval(all, { connected: true, routes: true, running: true, scope: 'all', defaultSite: 'site-demo-01' });
  ok(document.getElementById('btn-eval').disabled && document.getElementById('btn-eval-all').disabled && document.getElementById('btn-eval-all').attrs['aria-busy'] === 'true' && document.getElementById('btn-eval').attrs['aria-busy'] === 'false', 'eval panel: while all routes run both buttons are disabled and only "All routes" is busy');
  P.renderEval(all, { connected: false, routes: true });
  ok(document.getElementById('btn-eval').disabled && /disconnected/.test(textOf(document.getElementById('eval-why'))), 'eval panel: buttons are disabled with a reason when the server is disconnected');
  P.renderEval({ ...RT.routeEvalResult(ROUTE3, site1Eval, 20) }, { connected: true, routes: true, defaultSite: 'site-demo-01' });
  const t3 = textOf(body);
  ok(t3.includes('Junction arm') && t3.includes(P.FREEZE_NOTE) && findAll(body, (n) => n.tag === 'table' && hasClass(n, 'routes-table')).length === 0, 'eval panel: one non-default route shows its name, its own table and the freeze note');
  ok(/FAIL/.test(t3), 'eval panel: a scenario that missed is shown as FAIL, not hidden');
  P.renderEval(site1Eval, { connected: true, routes: true, defaultSite: 'site-demo-01' });
  ok(!textOf(body).includes('Thresholds frozen'), 'eval panel: the plain default-route result (no site_id) shows no freeze note');
  P.renderEval({ label: 'SYNTHETIC', sites: {}, summary: [] }, { connected: true, routes: true });
  ok(/no routes/.test(textOf(body)), 'eval panel: an all-routes result with no routes says so');
  P.renderEval(site1Eval, { connected: true, routes: false });
  ok(document.getElementById('btn-eval-all').hidden === true && textOf(document.getElementById('btn-eval-text')) === 'Run eval', 'eval panel: on a server without routes there is the single "Run eval" button');
}

// ---------- static markup ----------

{
  const html = fs.readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  ok(/<select id="route"[^>]*>/.test(html) && /<label for="route">/.test(html), 'index.html: a labelled route selector');
  ok(html.indexOf('id="route"') < html.indexOf('id="scenario"'), 'index.html: the route selector comes before the scenario picker (tab order)');
  ok(/id="btn-eval-all"/.test(html) && /id="route-tag"/.test(html), 'index.html: an All routes button and a route tag by the map title');
  const css = fs.readFileSync(new URL('../app.css', import.meta.url), 'utf8');
  ok(!/font-style:\s*italic/.test(css.slice(css.indexOf('v1.4 routes'))), 'app.css: no italic in the new rules');
  ok(/prefers-reduced-motion/.test(css) && !/animation:/.test(css.slice(css.indexOf('v1.4 routes'))), 'app.css: the new rules add no animation');
}

console.log(failures ? `\n${failures} route check(s) FAILED` : '\nroutes: all checks passed');
if (import.meta.url === pathToFileURL(process.argv[1]).href) process.exit(failures ? 1 : 0);
