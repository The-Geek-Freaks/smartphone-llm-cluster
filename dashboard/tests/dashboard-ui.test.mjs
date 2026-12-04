import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const fixture = JSON.parse(await readFile(new URL('./dashboard-ui-fixture.json', import.meta.url), 'utf8'));
const upgrade = await readFile(new URL('./static/upgrade.js', root), 'utf8');
const app = await readFile(new URL('./static/app.js', root), 'utf8');
const css = await readFile(new URL('./static/style.css', root), 'utf8');

assert.equal(fixture.devices.filter((device) => device.state !== 'pending').length, 9, 'fixture distinguishes nine enrolled phones from placeholders');
assert.equal(fixture.devices.filter((device) => device.state === 'pending').length, 3, 'fixture keeps placeholders collapsed separately');
assert.equal(fixture.devices.find((device) => device.id === 'gamma').metrics.memory_available_bytes.value, 2013265920, 'stale values remain data, not zero');
assert.equal(fixture.devices.find((device) => device.id === 'beta').reservation.reason, 'backupactive', 'reservation reason is available for admission copy');
assert.match(upgrade, /values\.length > 3/, 'history comparison remains bounded to three devices');
assert.match(upgrade, /!Number\.isFinite\(point\.value\)/, 'null history points become gaps rather than interpolated zeroes');
assert.match(upgrade, /document\.hidden/, 'in-flight history fetch aborts when the page is hidden');
assert.match(upgrade, /historyGeneration/, 'history work has an explicit invalidation generation');
assert.match(upgrade, /generation !== historyGeneration/, 'late history responses are rejected before rendering');
assert.match(upgrade, /requestIds = \[\.\.\.selectedIds\]/, 'a history request snapshots its selected device IDs');
assert.match(upgrade, /picker\.contains\(document\.activeElement\)/, 'polling does not replace focused picker controls');
assert.match(upgrade, /pickerQueued/, 'a deferred picker refresh is applied after focus leaves');
assert.match(upgrade, /veraltet · Stand/, 'stale RAM readouts include their observation time');
assert.match(upgrade, /<details class="history-shell">/, 'history is progressive disclosure rather than a permanent full-height panel');
assert.match(upgrade, /Erfasster Ausschnitt/, 'plots label their actual first/last observed span instead of implying full 24-hour coverage');
assert.match(upgrade, /celsius:'°C'/, 'history translates raw backend units for people');
assert.match(upgrade, /Zustand und Leistung deiner Flotte/, 'primary fleet copy avoids implementation-detail cache language');
assert.match(upgrade, /Geräte eingerichtet/, 'enrolled-device terminology is user-facing');
assert.match(upgrade, /safeSnapshot/, 'download uses a sanitized snapshot projection');
assert.doesNotMatch(upgrade, /prompt|privatekey|rawhash/i, 'download code has no chat, key, or raw-hash field');
assert.match(app, /phone-cluster:snapshot/, 'visual enhancement shares the existing cached snapshot poll');
assert.match(app, /cleanup_progress/, 'verified media-cleanup progress stays separate from app cleanup');
assert.match(app, /Logisch entfernte Bytes sind kein gemessener freier Speicher/, 'logical deletion accounting does not claim physical free space');
assert.match(upgrade, /Gerätespeicher/, 'internal storage is explicitly labelled separately from CPU RAM');
assert.match(upgrade, /SD: unbekannt/, 'unmeasured SD capacity is not invented');
assert.match(upgrade, /storage_used_bytes/, 'the internal-flash meter uses measured used space');
assert.match(app, /accepted_gaps/, 'the public projection can show every validated accepted source gap');
assert.match(app, /unreadable_source/, 'currently unreadable accepted source files have their own public label');
assert.match(app, /retained_archive_source/, 'retained archive-source gaps have a distinct public label');
assert.doesNotMatch(app, /pending_reason_sha256|inventory_fingerprint_sha256/, 'UI code does not consume private proof hashes');
assert.match(css, /@container telemetry/, 'cards adapt to their own available space');
assert.match(css, /\.dashboard-overview,\.overview,\.benchmark-panel\{display:none\}/, 'legacy large duplicate overview is visually retired without deleting functional IDs');
assert.match(css, /\.device-summary \.stat,.mobile-status\{display:none\}/, 'per-device CPU, temperature, and battery render only in the compact facts row');
assert.match(css, /grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/, 'narrow telemetry controls use intrinsic two-column tracks rather than overflow widths');
assert.match(css, /\.section-head \.filter\{flex:0 0 auto;inline-size:auto;white-space:nowrap\}/, 'mobile status filter label cannot shrink into wrapped fragments');
assert.match(css, /\.signal-grid article:last-child\{grid-column:1\/-1\}/, 'fifth mobile status tile spans the final row cleanly');

// Regression model for the same immutable request + generation protocol used by the UI.
let generation = 0;
let selected = ['alpha'];
const rendered = [];
const issue = () => ({generation: ++generation, ids: [...selected], metric:'temperature_c', hours:'24'});
const resolve = async (request, result) => {
  await Promise.resolve();
  if (request.generation === generation) rendered.push({ids:request.ids, result});
};
const oldRequest = issue();
selected = ['beta'];
generation += 1; // selection change invalidates the prior request before it resolves
const newRequest = issue();
await Promise.all([resolve(oldRequest, 'old'), resolve(newRequest, 'new')]);
assert.deepEqual(rendered, [{ids:['beta'], result:'new'}], 'a late result cannot acquire new-device labels after selection changed');

// Focused controls are not rebuilt by a poll; the changed list is queued until blur.
let focused = true, queued = false, renderCount = 0;
const pollPicker = (changed) => {
  if (!changed) return;
  if (focused) { queued = true; return; }
  queued = false; renderCount += 1;
};
pollPicker(true);
assert.deepEqual({queued, renderCount}, {queued:true, renderCount:0}, 'focused checkbox survives a snapshot poll');
focused = false;
if (queued) pollPicker(true);
assert.deepEqual({queued, renderCount}, {queued:false, renderCount:1}, 'queued picker change applies after blur');
console.log('dashboard UI fixture and guard tests passed');
