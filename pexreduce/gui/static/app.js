// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2026 Alex Liu
// pexreduce GUI. P1 Run · P2 Explain, What-if, LLM prompt · P3 click a net or stage. Plain JS, no external files.
// Everything shown comes from the server API, which reads what the CLI wrote; jobs run the CLI itself.
'use strict';
const $ = (s) => document.querySelector(s);
// an SVG from a run folder, made safe to put into the page: parsed as XML, then only the drawing elements the tool
// writes are kept (an allowlist, names compared lower-case: <FOREIGNOBJECT> or <Script> cannot slip through), every
// on* / srcdoc / style-url attribute is dropped, and a link may only be a relative path or #anchor (no scheme)
const SVG_OK = new Set(['svg', 'g', 'path', 'polyline', 'polygon', 'line', 'rect', 'circle', 'ellipse', 'text', 'tspan',
  'title', 'desc', 'defs', 'marker', 'lineargradient', 'radialgradient', 'stop', 'clippath', 'a']);
function safeSvg(text) {
  const doc = new DOMParser().parseFromString(text.slice(text.indexOf('<svg')), 'image/svg+xml');
  const root = doc.documentElement;
  if (!root || root.localName.toLowerCase() !== 'svg' || doc.querySelector('parsererror')) return '';
  for (const el of [...root.querySelectorAll('*')]) {
    if (!SVG_OK.has(el.localName.toLowerCase())) el.remove();
  }
  for (const el of [root, ...root.querySelectorAll('*')]) {
    for (const a of [...el.attributes]) {
      const n = a.localName.toLowerCase(), v = a.value.replace(/\s+/g, '').toLowerCase();
      const link = n === 'href' || n === 'src' || n === 'action' || n === 'formaction';
      if (n.startsWith('on') || n === 'srcdoc' || (link && /^[a-z][a-z0-9+.-]*:/.test(v)) || (n === 'style' && v.includes('url('))) {
        el.removeAttributeNode(a);
      }
    }
  }
  return new XMLSerializer().serializeToString(root);
}
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fileUrl = (p) => '/files/' + p.split('/').map(encodeURIComponent).join('/');

const S = { configs: [], sel: null, lastSel: null, job: null, since: 0, timer: null, tab: 'run', picks: [], stages: {},
            whatifFile: null, promptKind: 'whatif', promptReq: '' };
const enc = encodeURIComponent;
const card = (html) => `<div class="card">${html}</div>`;
const cfgOf = (p) => S.configs.find((c) => c.path === p) || {};
const isBlock = (p) => ['block', 'internal'].includes(cfgOf(p).mode);   // no pi level

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-Token': window.PEX_TOKEN },
  };
  const r = await fetch(path, opt);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

// ------------------------------------------------------------------ config list
async function loadProject(keep, init) {
  const p = init || await api('/api/project');
  S.configs = p.configs;
  $('#rootname').textContent = '· ' + p.root.split('/').slice(-1)[0];
  const box = $('#configs');
  box.innerHTML = '';
  for (const c of p.configs) {
    const d = document.createElement('div');
    d.className = 'cfg' + (S.sel === c.path ? ' on' : '');
    d.innerHTML = `<div class="t">${esc(c.file)}${c.mode === 'block' ? ' <span class="pill mode" title="block mode: whole netlist + your testbench">block</span>'
      : c.mode === 'internal' ? ' <span class="pill mode" title="internal event: trigger + targets inside a block, from your simulation">internal</span>' : ''}</div><div class="s">${statusLine(c)}</div>`;
    d.onclick = () => select(c.path);
    box.appendChild(d);
  }
  if (!p.configs.length) box.innerHTML = '<div class="muted pad">no configs/*.yaml</div>';
  if (keep && S.sel) select(S.sel, true);
}

function statusLine(c) {
  if (c.error) return '<span class="pill bad">config error</span>';
  const r = c.run || {};
  if (!r.exists) return '<span class="pill none">not run yet</span>';
  const st = r.levels.map((l) => l.status).filter((s) => s !== 'REFERENCE');   // the DSPF row is the reference
  const bad = st.some((s) => s && s !== 'PASS' && s !== 'NOT VERIFIED' && s !== 'INFO');      // INFO: pi / CDL, never fail
  const nv = st.length && st.every((s) => s === 'NOT VERIFIED');
  const pill = bad ? '<span class="pill bad">FAIL</span>' : nv ? '<span class="pill none">not verified</span>'
    : '<span class="pill ok">PASS</span>';
  return `${pill} ${esc(r.when)}`;
}

// ------------------------------------------------------------------ one config
async function select(path, quiet, cached) {
  const changed = S.lastSel !== path;
  S.sel = path; S.lastSel = path;
  if (changed) S.picks = [];
  setHash();
  document.querySelectorAll('#configs .cfg').forEach((d, i) => d.classList.toggle('on', S.configs[i] && S.configs[i].path === path));
  $('#newcfg').classList.remove('on');
  let c = cached;
  if (!c) {
    try { c = await api('/api/config?path=' + encodeURIComponent(path)); }
    catch (e) { $('#cfgcard').innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  }
  renderConfig(c);
  renderResults(c);
  if (!quiet) { window.scrollTo(0, 0); if (S.tab !== 'run') showTab(S.tab); }
}

function setHash() {
  const c = S.sel || S.lastSel;
  history.replaceState(null, '', '#' + (c ? 'cfg=' + enc(c) : 'new') + (S.tab !== 'run' ? '&tab=' + S.tab : ''));
}

// ------------------------------------------------------------------ tabs
function showTab(t) {
  S.tab = t;
  document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('on', b.dataset.tab === t));
  for (const x of ['run', 'explain', 'whatif', 'prompt', 'names']) $('#tab-' + x).classList.toggle('hidden', x !== t);
  hideMenu();
  setHash();
  const cfg = S.sel || S.lastSel;
  if (t === 'explain') return renderExplain(cfg);
  if (t === 'whatif') return renderWhatif(cfg);
  if (t === 'prompt') renderPrompt(cfg);
  if (t === 'names') return renderNames(cfg);
  return Promise.resolve();
}

function renderConfig(c) {
  const busy = S.job && (S.job.state === 'running' || S.job.state === 'queued');
  if (c.error) {
    $('#cfgcard').innerHTML = `<h2>${esc(c.file)}</h2><p class="err">The config does not load:\n${esc(c.error)}</p>
      <details open><summary>YAML</summary><pre class="yaml">${esc(c.text)}</pre></details>`;
    return;
  }
  const evs = c.events.map((e) => `<label><input type="checkbox" class="ev" value="${esc(e)}" checked> ${esc(e)}</label>`).join(' ');
  $('#cfgcard').innerHTML = `
    <h2>${esc(c.name)}</h2><div class="muted">${esc(c.path)}</div>
    <div class="kv">
      ${c.mode === 'internal' ? '' : `<div>netlist</div><div><code>${esc(c.netlist)}</code> (top ${esc(c.top)})</div>`}
      ${c.mode === 'internal' ? `<div>mode</div><div><b>internal event</b>: a path inside a block, cut and replayed from your simulation</div>
      <div>source</div><div><a href="#cfg=${enc(c.source)}">${esc(c.source)}</a> <span class="muted">(${esc(c.source_level)} level: its testbench makes the event)</span></div>
      <div>trigger</div><div>${esc(c.trigger)}</div>
      <div>boundary</div><div>${c.boundary_stages ? esc(c.boundary_stages) + ' driver stage(s) of the trigger in the cut' : 'the trigger net is replayed at its driver pin'}</div>
      ${c.events.length > 1 ? `<div>events</div><div>${esc(c.events.join(', '))} <span class="muted">(one folder each; the table shows the first)</span></div>` : ''}
      <div>pass when</div><div>every measure within ${esc((100 * (c.target || 0.05)).toFixed(1))} % of the cut's full DSPF</div>`
      : c.mode === 'block' ? `<div>mode</div><div><b>block</b>: the whole netlist, your testbench on every level</div>
      <div>testbench</div><div>${c.testbench ? `<a href="${fileUrl(c.testbench)}" target="_blank">${esc(c.testbench_name)}</a>`
        : `<code>${esc(c.testbench_path)}</code>`} <span class="muted">({NETLIST} = each level; its .measure results are compared)</span></div>
      <div>start state</div><div>${esc(c.init) || '<span class="muted">none (init: not set)</span>'}</div>
      <div>pass when</div><div>every measure within ${esc((100 * (c.target || 0.05)).toFixed(1))} % of the full DSPF${
        Object.keys(c.abs || {}).length ? '; absolute: ' + esc(Object.entries(c.abs).map(([k, v]) => `${k} ${v}`).join(', ')) : ''}</div>`
      : `<div>trigger</div><div>${esc(c.trigger)}</div>
      <div>events</div><div>${esc(c.events.join(', '))}</div>`}
      <div>output</div><div><code>${esc(c.output_dir)}</code></div>
    </div>
    <details><summary>show the YAML</summary><pre class="yaml">${esc(c.text)}</pre></details>
    <div class="row"><button class="sec" id="copynew">Copy into a new config</button>
      <span class="muted">edit it (or paste it into your LLM and paste the answer back), then Check and Save</span></div>
    ${levelGrid(c)}
    ${c.events.length > 1 ? '<div class="row"><span class="muted">events:</span> ' + evs + '</div>' : ''}
    <pre class="cmd" id="cmdpreview"></pre>
    <div class="row"><button class="btn" id="runbtn" ${busy ? 'disabled' : ''}>Run</button>
      <span class="muted" id="runnote">${busy ? 'a job is running; this one will wait for it' : ''}</span>
      <span style="margin-left:auto"></span>
      ${c.run && c.run.exists ? '<button class="mini danger" id="delres" title="move runs/… of this config to the trash">delete results</button>' : ''}
      ${c.protected ? '<span class="pill none" title="the demo needs this file">example: protected</span>'
        : '<button class="mini danger" id="delcfg" title="move this config (and its results) to the trash">delete config</button>'}</div>`;
  const preview = () => {
    const ev = [...document.querySelectorAll('.ev')].filter((x) => x.checked).map((x) => x.value);
    const all = ev.length === c.events.length;
    const lv = levelState(c);
    $('#cmdpreview').textContent = 'python3 -m pexreduce run ' + c.path + lv.args
      + (all || !ev.length ? '' : ' --events ' + ev.join(' '));
    return { ev: all ? [] : ev, lv };
  };
  wireLevels(c, preview);
  $('#copynew').onclick = () => renderPaste(c.text, c.file.replace(/\.ya?ml$/, '') + '_v2.yaml');
  if ($('#delres')) $('#delres').onclick = async () => {
    if (!confirm(`Move all results of ${c.file} to the trash?\n${c.output_dir} (run report, netlists, explain / what-if results)`)) return;
    if (await removeThings({ what: 'results', config: c.path })) { S.stages = {}; await loadProject(true); }
  };
  if ($('#delcfg')) $('#delcfg').onclick = async () => {
    const withRes = c.run && c.run.exists;
    if (!confirm(`Move ${c.path}${withRes ? ' and its results (' + c.output_dir + ')' : ''} to the trash?`)) return;
    if (await removeThings({ what: 'config', config: c.path, results: withRes })) {
      S.sel = null; S.lastSel = null; S.stages = {};
      await loadProject(false);
      $('#cfgcard').innerHTML = '<p class="muted">Pick a run config on the left.</p>'; $('#results').innerHTML = '';
    }
  };
  document.querySelectorAll('#cfgcard input.ev').forEach((x) => (x.onchange = preview));
  preview();
  $('#runbtn').onclick = async () => {
    const { ev, lv } = preview();
    if (!ev.length && document.querySelectorAll('.ev').length && ![...document.querySelectorAll('.ev')].some((x) => x.checked)) {
      $('#runnote').textContent = 'pick at least one event'; return;
    }
    try {
      const body = { kind: 'run', config: c.path, events: ev, label: 'run ' + c.file };
      if (lv.changed) Object.assign(body, { sim: lv.sim, netlists: lv.netlists });
      if (lv.rerun.length) body.rerun = lv.rerun;
      if (lv.rxon) Object.assign(body, { reuse_external: true, reuse_from: lv.rxdirs });
      const j = await api('/api/jobs', body);
      watch(j.id, j);
    } catch (e) { $('#runnote').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
}

// ---- run levels: write netlist / simulate + compare, per level (overrides the YAML levels: section for this run)
const LEVELS = [['dspf', 'DSPF (full)', 'the input; the reference every level is compared with'],
  ['pathcut', 'path cut', 'the path with its full RC, nothing reduced'],
  ['polygon', 'polygon', 'one R per layer shape'],
  ['reduced', 'reduced', 'a few R per net (always written: pi, explain and what-if use it)'],
  ['pi', 'pi (simplest)', 'one C1-R-C2 per net'],
  ['cdl', 'CDL (no parasitics)', 'the pre-layout netlist as it is; same stimulus and models']];
const LOCKED = ['dspf', 'reduced', 'cdl'];
const BLOCK_TIPS = { reduced: 'a few R per net, the whole netlist (always written)', polygon: 'one R per layer shape, the whole netlist' };
const lvList = (c) => (c.mode === 'internal'
  ? LEVELS.filter(([k]) => ['dspf', 'polygon', 'reduced', 'pi', 'cdl'].includes(k)).map(([k, n, t]) => [k,
    k === 'dspf' ? 'DSPF of the cut' : k === 'cdl' ? 'CDL of the cut (no parasitics)' : k === 'pi' ? 'pi (info)' : n,
    k === 'dspf' ? 'the path + loads with their full RC: the reference' : k === 'cdl' ? 'the same transistors, every net an ideal wire'
      : k === 'pi' ? 'one C1-R-C2 per net of the cut, from the finest reduced level (information, never fails the run)' : t])
  : c.mode === 'block'
  ? LEVELS.filter(([k]) => ['dspf', 'polygon', 'reduced', 'cdl'].includes(k)).map(([k, n, t]) => [k, n, BLOCK_TIPS[k] || t])
  : LEVELS);

function levelGrid(c) {
  const y = c.levels || {};
  const rows = lvList(c).map(([k, name, tip]) => {
    const v = y[k] || {};
    const lock = LOCKED.includes(k);
    const noCdl = k === 'cdl' && !c.has_cdl;
    return `<tr title="${esc(tip)}"><td>${esc(name)}</td>
      <td class="c"><input type="checkbox" class="lvn" data-k="${k}" ${lock || v.netlist ? 'checked' : ''} ${lock ? 'disabled' : ''}>${lock ? '<span class="muted"> always</span>' : ''}</td>
      <td class="c"><input type="checkbox" class="lvs" data-k="${k}" ${v.sim && !noCdl ? 'checked' : ''} ${noCdl ? 'disabled title="the config has no input.cdl"' : ''}>${noCdl ? '<span class="muted"> no CDL</span>' : ''}</td>
      <td class="c"><input type="checkbox" class="lvr" data-k="${k}" title="simulate again even if a finished simulation with the same deck and inputs exists (here or in another run)"></td>
      <td class="found muted" data-k="${k}"></td></tr>`;
  }).join('');
  return `<div class="levels"><table class="lvgrid"><tr><th>level</th><th>write netlist</th><th>simulate + compare</th>
      <th title="by default whatever was built / simulated before with the same inputs is reused (matched by content, not by name); tick to do it again">rerun</th><th>found</th></tr>
    <tr title="netlists built before with the same inputs + YAML settings are reused (this run folder or another run: linked)"><td><i>netlists (all levels)</i></td>
      <td class="c muted">build</td><td></td><td class="c"><input type="checkbox" class="lvr" data-k="netlists" title="build the netlists again"></td>
      <td class="found muted" data-k="netlists"></td></tr>${c.mode === 'internal' ? `
    <tr title="the simulation of the source config whose waveforms make the cut's stimulus (reused when its deck and inputs match)"><td><i>source simulation</i></td>
      <td class="c muted">your testbench</td><td></td><td class="c"><input type="checkbox" class="lvr" data-k="source" title="simulate the source again"></td>
      <td class="found muted" data-k="source"></td></tr>` : ''}${rows}</table>
    <div class="lvside"><div id="lvdiff" class="muted"></div>
      <div class="row"><button class="mini" id="lvfind" title="netlists and simulations of this run folder or of other runs with the same inputs: reused, not redone">Search existing results</button></div>
      <div class="row" style="font-size:12px"><label title="also reuse netlists / simulations found in these folders (default: this project only); results are linked"><input type="checkbox" id="rxon"> also search other folders</label></div>
      <div class="row"><input id="rxdirs" placeholder="folders, comma separated (e.g. /data/other_project/runs)" style="width:100%;font-size:12px"></div>
      <div class="row"><button class="mini" id="lvreset">Reset to YAML</button>
      <button class="mini" id="lvsave" ${c.protected ? 'disabled title="protected example: copy it into a new config first"' : 'title="write these levels into the config file (the old file goes to the trash)"'}>Save into YAML</button></div>
      <div class="muted" style="font-size:12px">simulating a level writes its netlist; comparing needs the DSPF simulation</div></div></div>`;
}

function levelState(c) {
  const y = c.levels || {};
  const sim = [], netlists = [], diff = [];
  for (const [k, name] of lvList(c)) {
    const n = document.querySelector(`.lvn[data-k="${k}"]`).checked, s = document.querySelector(`.lvs[data-k="${k}"]`).checked;
    if (s) sim.push(k);
    if (n && !LOCKED.includes(k)) netlists.push(k);
    const yv = y[k] || {};
    if (!LOCKED.includes(k) && !!yv.netlist !== n) diff.push(`${name} netlist ${n ? 'on' : 'off'}`);
    if (!!yv.sim !== s) diff.push(`${name} sim ${s ? 'on' : 'off'}`);
  }
  const changed = diff.length > 0;
  const rerun = [...document.querySelectorAll('.lvr')].filter((x) => x.checked).map((x) => x.dataset.k);
  const rxon = !!($('#rxon') && $('#rxon').checked);
  const rxdirs = rxon ? ($('#rxdirs').value || '').split(',').map((x) => x.trim()).filter(Boolean) : [];
  return { sim, netlists, changed, diff, rerun, rxon, rxdirs,
    args: (changed ? ` --sim ${sim.join(',') || 'none'} --netlists ${netlists.join(',') || 'none'}` : '')
      + (rerun.length ? ` --rerun ${rerun.join(',')}` : '') + (rxon ? ' --reuse-from' + rxdirs.map((d) => ' ' + d).join('') : '') };
}

function wireLevels(c, preview) {
  const fix = (e) => {
    const dspf = document.querySelector('.lvs[data-k="dspf"]');
    if (e && e.target.classList.contains('lvs') && e.target.checked && e.target.dataset.k !== 'dspf') dspf.checked = true;
    if (e && e.target === dspf && !dspf.checked) document.querySelectorAll('.lvs').forEach((x) => (x.checked = false));
    for (const [k] of lvList(c)) {
      const n = document.querySelector(`.lvn[data-k="${k}"]`), s = document.querySelector(`.lvs[data-k="${k}"]`);
      if (LOCKED.includes(k)) continue;
      if (s.checked) n.checked = true;
      n.disabled = s.checked;
      n.title = s.checked ? 'simulated, so it is written' : '';
    }
    const st = levelState(c);
    $('#lvdiff').innerHTML = st.changed ? '<b>differs from the YAML:</b> ' + esc(st.diff.join(', ')) : 'as in the YAML';
    $('#lvsave').disabled = c.protected || !st.changed;
    preview();
  };
  document.querySelectorAll('.lvn, .lvs').forEach((x) => (x.onchange = fix));
  document.querySelectorAll('.lvr').forEach((x) => (x.onchange = () => preview()));
  const rxKey = 'pexreduce.reuse_from';                 // remembered in this browser (all configs of the project)
  try { const v = JSON.parse(localStorage.getItem(rxKey) || '{}'); $('#rxon').checked = !!v.on; $('#rxdirs').value = v.dirs || ''; } catch (e) { /* none yet */ }
  const rxSave = () => { try { localStorage.setItem(rxKey, JSON.stringify({ on: $('#rxon').checked, dirs: $('#rxdirs').value })); } catch (e) { /* private mode */ } preview(); };
  $('#rxon').onchange = rxSave; $('#rxdirs').oninput = rxSave;
  $('#lvfind').onclick = async () => {
    const cells = document.querySelectorAll('td.found');
    cells.forEach((x) => (x.textContent = '…'));
    try {
      const st0 = levelState(c);
      const r = await (await fetch('/api/reuse?config=' + encodeURIComponent(c.path)
        + (st0.rxon ? '&external=1&dirs=' + encodeURIComponent(st0.rxdirs.join(',')) : ''))).json();
      if (r.error) throw new Error(r.error);
      const where = (xs) => [...new Set(xs)].map((w) => (w === 'this run' ? 'this run' : 'linked from ' + w)).join('; ');
      cells.forEach((x) => (x.textContent = ''));
      const nl = r.units.filter((u) => u.netlists);
      const cn = document.querySelector('td.found[data-k="netlists"]');
      cn.innerHTML = !r.enabled ? 'reuse off (reduce.reuse: false)'
        : nl.length ? `<b>${nl.length === r.units.length ? 'all' : nl.length + ' of ' + r.units.length}</b> ${r.units.length > 1 ? 'events' : ''} reused: ${esc(where(nl.map((u) => u.netlists)))}`
          : r.internal ? 'none yet: the cut is made from the source simulation by this run'
            : 'none: built by this run';
      if (r.internal && nl.length) cn.title = 'the cut is made again from the source simulation each run; its netlists are reused when it comes out the same';
      for (const [k, w] of Object.entries(r.levels || {})) {
        const td = document.querySelector(`td.found[data-k="${k}"]`);
        if (td) td.innerHTML = k === 'source' ? `found: ${esc([...new Set(w)].join('; '))}` : `simulated: ${esc(where(w))}`;
        if (td) td.title = 'reused when the deck and its inputs match (by content); tick rerun to simulate again';
      }
      document.querySelectorAll('td.found').forEach((x) => { if (!x.innerHTML) x.textContent = '—'; });
    } catch (e) { cells.forEach((x) => (x.textContent = '')); $('#lvdiff').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
  $('#lvreset').onclick = () => {
    for (const [k] of lvList(c)) {
      const v = (c.levels || {})[k] || {};
      if (!LOCKED.includes(k)) document.querySelector(`.lvn[data-k="${k}"]`).checked = !!v.netlist;
      const s = document.querySelector(`.lvs[data-k="${k}"]`);
      if (!s.disabled) s.checked = !!v.sim;
    }
    fix();
  };
  $('#lvsave').onclick = async () => {
    const st = levelState(c);
    const lv = {};
    for (const [k] of lvList(c)) lv[k] = { netlist: LOCKED.includes(k) || st.netlists.includes(k), sim: st.sim.includes(k) };
    if (!confirm(`Write these levels into ${c.path}?\n${st.diff.join('\n')}\n\nThe old file goes to the trash.`)) return;
    try {
      const r = await api('/api/config/levels', { config: c.path, levels: lv });
      if (!r.ok) { $('#lvdiff').innerHTML = `<span class="err">${esc(r.error)}</span>`; return; }
      c.levels = lv; c.text = r.text;
      const pre = document.querySelector('#cfgcard pre.yaml');
      if (pre) pre.textContent = r.text;
      fix();
      $('#lvdiff').innerHTML = 'saved into the YAML';
    } catch (e) { $('#lvdiff').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
  fix();
}

function renderResults(c) {
  const r = (c && c.run) || {};
  if (c.error || !r.exists) { $('#results').innerHTML = c.error ? '' : '<div class="card muted">No run yet for this config.</div>'; return; }
  if (r.mode === 'block') return renderBlockResults(c, r);
  const links = [['Run report', r.report], ['Summary', r.summary], ['Explain / what-if history', r.history]]
    .filter((l) => l[1]).map((l) => `<a href="${fileUrl(l[1])}" target="_blank">${l[0]}</a>`).join('');
  let h = `<div class="card"><h2>Last run <span class="muted" style="font-weight:400;font-size:14px">${esc(r.when)}</span></h2>
    <div class="links">${links}</div>`;
  const events = [...new Set(r.levels.map((l) => l.event))];
  for (const ev of events) {
    const rows = r.levels.filter((l) => l.event === ev).map((l) => {
      const st = l.status === 'PASS' ? '<span class="pill ok">PASS</span>'
        : l.status === 'REFERENCE' ? '<span class="pill none" title="every level is compared with this simulation">reference</span>'
        : l.status === 'INFO' ? '<span class="pill none" title="pi level: shown for insight, never fails the run">info</span>' : l.status === 'NOT VERIFIED'
        ? '<span class="pill none">not verified</span>' : `<span class="pill bad">${esc(l.status || '?')}</span>`;
      const nl = l.path ? `<a href="#" class="showpath" data-path="${esc(l.path)}" title="large file: shows the path, does not open it">netlist</a>`
        : l.netlist ? `<a href="${fileUrl(l.netlist)}" target="_blank">netlist</a>` : '';
      return `<tr><td>${esc(l.level)}</td><td class="n">${esc(l.R)}</td><td class="n">${esc(l.C)}</td><td class="n">${esc(l.Cc)}</td>
        <td class="n">${esc(l.MOSFET)}</td><td class="n">${l.worst !== '' ? esc(l.worst) + ' %' : ''}</td><td>${st}</td><td>${nl}</td></tr>`;
    }).join('');
    const w = (r.waves || []).find((x) => x.event === ev) || {};
    h += `<h3>Event ${esc(ev)}${w.schematic ? ` · <a href="${fileUrl(w.schematic)}" target="_blank" style="font-weight:400">schematic</a>` : ''}</h3>
      <table><tr><th>level</th><th class="n">R</th><th class="n">C (ground)</th><th class="n">Cc</th><th class="n">MOSFET</th><th class="n">worst error vs full</th><th>status</th><th></th></tr>${rows}</table>`;
    if (w.waterfall) h += `<figure><div class="wf" data-src="${esc(w.waterfall)}"><img src="${fileUrl(w.waterfall)}" alt="path waterfall"></div>
      <figcaption>Path waterfall (full DSPF) · click an underlined net or "stage K" for explain / what-if / prompt ·
      <a href="${fileUrl(w.waterfall)}" target="_blank">open</a></figcaption></figure>`;
    if (w.neighbours) h += `<details><summary>coupled nets that move (neighbour panels)</summary><figure><img src="${fileUrl(w.neighbours)}" alt="neighbours"></figure></details>`;
    h += monFigures(w.monitor);
  }
  $('#results').innerHTML = h + '</div>';
  hotWaterfalls(c.path);
  document.querySelectorAll('#results .showpath').forEach((a) => (a.onclick = (e) => {
    e.preventDefault();                               // large DSPF: show where it is, never load it in the browser
    const tr = a.closest('tr');
    let nx = tr.nextElementSibling;
    if (nx && nx.classList.contains('pathrow')) { nx.remove(); return; }
    nx = document.createElement('tr');
    nx.className = 'pathrow';
    nx.innerHTML = `<td colspan="8"><code class="sel">${esc(a.dataset.path)}</code> <button class="mini">copy path</button>
      <span class="muted">large file: open it in your editor</span></td>`;
    tr.after(nx);
    const code = nx.querySelector('code');
    const r = document.createRange(); r.selectNodeContents(code);
    getSelection().removeAllRanges(); getSelection().addRange(r);
    nx.querySelector('button').onclick = async (ev) => {
      try { await navigator.clipboard.writeText(a.dataset.path); ev.target.textContent = 'copied'; }
      catch (_) { ev.target.textContent = 'selected: press Ctrl+C'; }
    };
  }));
}

// block mode: one row per level (whole netlist), then every .measure with its value and error per level
const statusPill = (s) => (s === 'PASS' ? '<span class="pill ok">PASS</span>'
  : s === 'REFERENCE' ? '<span class="pill none" title="every level is compared with this simulation">reference</span>'
  : s === 'INFO' ? '<span class="pill none" title="cdl: no parasitics, shown for insight, never fails the run">info</span>'
  : s === 'NOT VERIFIED' ? '<span class="pill none">not simulated</span>' : `<span class="pill bad">${esc(s || '?')}</span>`);
const si = (v) => {                                   // 1.734e-10 -> 173.4p (engineering notation, SPICE prefixes)
  if (v === 0) return '0';
  const a = Math.abs(v), P = [[1e-15, 'f'], [1e-12, 'p'], [1e-9, 'n'], [1e-6, 'u'], [1e-3, 'm'], [1, ''], [1e3, 'k'], [1e6, 'meg']];
  let [m, u] = P[0];
  for (const [f, x] of P) if (a >= f) [m, u] = [f, x];
  return (v / m).toPrecision(4).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '') + u;
};
const fmtv = (v) => (v === null || v === undefined ? 'failed' : si(+v));

function renderBlockResults(c, r) {
  const links = [['Run report', r.report], ['Summary', r.summary], ['Schematic (reduced)', r.schematic],
    ['Schematic (pre-layout CDL)', r.prelayout], ['Explain / what-if history', r.history]]
    .filter((l) => l[1]).map((l) => `<a href="${fileUrl(l[1])}" target="_blank">${l[0]}</a>`).join('');
  const rows = r.levels.map((l) => {
    const nl = l.path ? `<a href="#" class="showpath" data-path="${esc(l.path)}" title="large file: shows the path, does not open it">netlist</a>`
      : l.netlist ? `<a href="${fileUrl(l.netlist)}" target="_blank">netlist</a>` : '';
    const sim = [['testbench', l.testbench], ['mt0', l.mt0], ['log', l.log]].filter((x) => x[1])
      .map((x) => `<a href="${fileUrl(x[1])}" target="_blank">${x[0]}</a>`).join(' · ');
    const bad = l.bad && l.bad.length && l.status === 'FAIL' ? ` <span class="muted" title="${esc(l.bad.join(', '))}">${l.bad.length} out</span>` : '';
    return `<tr><td>${esc(l.level)}</td><td class="n">${esc(l.R)}</td><td class="n">${esc(l.C)}</td><td class="n">${esc(l.Cc)}</td>
      <td class="n">${esc(l.MOSFET)}</td><td class="n">${l.worst !== '' ? esc(l.worst) + ' %' : ''}</td><td>${statusPill(l.status)}${bad}</td>
      <td>${nl}</td><td>${sim}</td></tr>`;
  }).join('');
  const ml = r.measure_levels || [];
  const mrows = (r.measures || []).map((m) => `<tr><td><code>${esc(m.name)}</code>${m.abs != null ? ` <span class="muted" title="judged on the difference">±${esc(m.abs)}</span>` : ''}</td>
    <td class="n">${esc(fmtv(m.ref))}</td>${m.levels.map((x, i) => {
      const t = x.value === null || x.value === undefined ? 'failed'
        : m.abs != null && m.ref != null ? `${fmtv(x.value)} (Δ ${si(x.value - m.ref)})`
        : x.err !== null && x.err !== undefined ? `${fmtv(x.value)} (${x.err >= 0 ? '+' : ''}${x.err.toFixed(3)} %)` : fmtv(x.value);
      const cls = x.bad && !/^cdl/.test(ml[i] || '') ? ' class="n fail"' : ' class="n"';
      return `<td${cls}>${esc(t)}</td>`;
    }).join('')}</tr>`).join('');
  $('#results').innerHTML = card(`<h2>Last run <span class="muted" style="font-weight:400;font-size:14px">${esc(r.when)}</span></h2>
    <div class="links">${links}</div>
    <h3>Levels <span class="muted" style="font-weight:400">· ${r.source ? 'internal event: every level is the cut (path + loads), boundary nets replayed from your simulation' : 'block mode: every level is the whole netlist'}</span></h3>
    <table><tr><th>level</th><th class="n">R</th><th class="n">C (ground)</th><th class="n">Cc</th><th class="n">MOSFET</th>
      <th class="n">worst error vs full</th><th>status</th><th></th><th>simulation</th></tr>${rows}</table>
    <details ${(r.measures || []).length <= 12 ? 'open' : ''}><summary>Measures: value (error vs the full DSPF) · ${(r.measures || []).length} from your testbench</summary>
    <table><tr><th>measure</th><th class="n">full DSPF</th>${ml.map((x) => `<th class="n">${esc(x)}</th>`).join('')}</tr>${mrows}</table></details>
    ${r.source ? `<h3>Cut error <span class="muted" style="font-weight:400">· your simulation vs the cut's full DSPF (the table above is the reduction error)</span></h3>
      <table><tr><th>measure</th><th class="n">${esc(r.source.label || 'your simulation (full DSPF)')}, pre-cut</th><th class="n">cut, full DSPF</th><th class="n">error</th>${r.source.full ? '<th class="n" title="the full DSPF before the cut (your simulation is a reduced netlist)">full DSPF (pre-cut)</th>' : ''}${r.source.cdl ? '<th class="n" title="the whole block with no parasitics, same trigger edge and targets">full CDL (pre-cut)</th><th class="n">cut CDL</th>' : ''}</tr>${(r.source.rows || []).map((x) =>
        `<tr><td><code>${esc(x.name)}</code></td><td class="n">${x.source == null ? '—' : Number(x.source).toPrecision(4)}</td><td class="n">${x.cut == null ? '—' : Number(x.cut).toPrecision(4)}</td>
        <td class="n">${x.err == null ? '—' : (x.err >= 0 ? '+' : '') + Number(x.err).toFixed(3) + (x.name.startsWith('pk_') ? ' V' : ' %')}</td>${r.source.full ? `<td class="n">${x.full == null ? '—' : Number(x.full).toPrecision(4)}</td>` : ''}${r.source.cdl ? `<td class="n">${x.cdl_full == null ? '—' : Number(x.cdl_full).toPrecision(4)}</td><td class="n">${x.cdl_cut == null ? '—' : Number(x.cdl_cut).toPrecision(4)}</td>` : ''}</tr>`).join('')}</table>` : ''}
    ${r.two_ref ? `<h3>Every level against both references <span class="muted" style="font-weight:400">· reduction = vs the cut DSPF; total = vs ${esc(r.two_ref.full_label || '')} (cut + reduction)${r.two_ref.full ? ': verify.target judges the total' : ': no full reference, the reduction is judged'}</span></h3>
      <table><tr><th>level</th><th class="n">reduction worst</th><th>reduction</th><th class="n">total worst</th><th>total</th></tr>${(r.two_ref.rows || []).map((x) => {
        const pc = (v) => v == null ? '—' : Number(v).toFixed(3) + ' %', t = x.total || {};
        return `<tr><td>${esc(x.label)}</td><td class="n">${x.level === 'dspf' ? '(reference)' : pc(x.reduction.worst)}</td><td>${esc(x.reduction.status || '—')}</td><td class="n">${pc(t.worst)}</td><td class="${String(t.status || '').startsWith('FAIL') ? 'err' : ''}">${esc(t.status || '—')}</td></tr>`;
      }).join('')}</table>` : ''}
    ${wfFigures(r, 'Waterfall from your testbench (full DSPF): inputs, the stage nets that switch and the outputs, sorted by the first 50 % crossing after the first input edge')}
    ${monFigures(r.monitor)}
    <div class="muted" style="font-size:12px">Explain and What-if: stage K = the output net of the K-th cell in logic-depth
      order (from the inputs); any net also by name. What-if simulates your testbench on base and changed netlists.</div>`);
  hotWaterfalls(c.path);
  document.querySelectorAll('#results .showpath').forEach((a) => (a.onclick = (e) => {
    e.preventDefault();
    const tr = a.closest('tr');
    let nx = tr.nextElementSibling;
    if (nx && nx.classList.contains('pathrow')) { nx.remove(); return; }
    nx = document.createElement('tr');
    nx.className = 'pathrow';
    nx.innerHTML = `<td colspan="9"><code class="sel">${esc(a.dataset.path)}</code> <span class="muted">large file: open it in your editor</span></td>`;
    tr.after(nx);
  }));
}

// monitor: a table (one row per watched node: the levels overlaid, max |dV| and 50 % shift vs the reference) and the
// chart of the row picked, drawn here from monitor.json; DSPF shown by default, click a level to add / remove it
const MON_COLORS = ['#191919', '#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#8a5cd8'];
function monFigures(m) {
  if (!m || !m.charts) return '';
  if (!m.json) {                                       // a run from before monitor.json: the drawn charts
    return `<details open><summary>Monitored nodes (monitor:) · <a href="${fileUrl(m.csv)}" target="_blank">monitor.csv</a></summary>
      ${m.charts.map((f) => `<figure><img src="${fileUrl(f)}" alt="${esc(f)}"></figure>`).join('')}</details>`;
  }
  setTimeout(() => monLoad(m.json), 0);
  return `<details open><summary>Monitored nodes (monitor:) · <a href="${fileUrl(m.csv)}" target="_blank">monitor.csv</a></summary>
    <div class="mon" data-src="${esc(m.json)}"><p class="muted">loading…</p></div></details>`;
}
async function monLoad(src) {
  const box = document.querySelector(`.mon[data-src="${CSS.escape(src)}"]`);
  if (!box) return;
  let d;
  try { d = await (await fetch(fileUrl(src))).json(); } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const lv = d.levels, ref = d.reference;
  const col = {}; lv.forEach((l, i) => { col[l.key] = MON_COLORS[i % MON_COLORS.length]; });
  S.monShow = S.monShow || {};
  const shown = (n) => (S.monShow[n] = S.monShow[n] || new Set([ref]));
  let cur = (S.monCur && d.names.some((x) => x.name === S.monCur)) ? S.monCur : (d.names[0] || {}).name;
  const draw = () => {
    const rows = d.names.map((e) => {
      const on = shown(e.name);
      const chips = lv.map((l) => e.waves[l.key] ? `<span class="lvchip${on.has(l.key) ? ' on' : ''}" data-n="${esc(e.name)}" data-l="${esc(l.key)}"
          style="--c:${col[l.key]}" title="${esc(l.label)}: node ${esc(e.nodes[l.key] || '')}">${esc(l.label)}</span>` : '').join('');
      const cmp = lv.filter((l) => l.key !== ref && e.compare[l.key]).map((l) => {
        const c = e.compare[l.key];
        return `<span style="white-space:nowrap"><span class="muted">${esc(l.label)}:</span> ${c.max_dv_mV} mV${c.t50_shift_ps !== undefined && c.t50_shift_ps !== '' ? ', ' + c.t50_shift_ps + ' ps' : ''}</span>`;
      }).join('<br>');
      return `<tr class="click${e.name === cur ? ' pick' : ''}" data-row="${esc(e.name)}"><td><b>${esc(e.name)}</b></td><td>${chips}</td><td style="font-size:12px">${cmp}</td></tr>`;
    }).join('');
    const e = d.names.find((x) => x.name === cur);
    box.innerHTML = `<table class="wide"><tr><th>node</th><th>overlay (click a level to show / hide; reference: ${esc((lv.find((l) => l.key === ref) || {}).label || ref)})</th>
        <th>vs reference: max |dV|, 50 % shift</th></tr>${rows}</table>${e ? monChart(e, lv, shown(e.name), col) : ''}`;
    box.querySelectorAll('.lvchip').forEach((c) => (c.onclick = (ev) => {
      ev.stopPropagation();
      const s = shown(c.dataset.n);
      if (s.has(c.dataset.l)) s.delete(c.dataset.l); else s.add(c.dataset.l);
      cur = S.monCur = c.dataset.n; draw();
    }));
    box.querySelectorAll('tr[data-row]').forEach((r) => (r.onclick = () => { cur = S.monCur = r.dataset.row; draw(); }));
  };
  draw();
}
function monChart(e, lv, on, col) {
  const W = 900, H = 300, L = 56, R = 16, T = 20, B = 34;
  const ser = lv.filter((l) => on.has(l.key) && e.waves[l.key]);
  if (!ser.length) return '<p class="muted">no level picked: click a level above</p>';
  let t0 = Infinity, t1 = -Infinity, v0 = Infinity, v1 = -Infinity;
  for (const l of ser) {
    const [t, v] = e.waves[l.key];
    t0 = Math.min(t0, t[0]); t1 = Math.max(t1, t[t.length - 1]);
    for (const x of v) { v0 = Math.min(v0, x); v1 = Math.max(v1, x); }
  }
  if (v1 - v0 < 1e-6) { v0 -= 0.05; v1 += 0.05; }
  const pad = 0.05 * (v1 - v0); v0 -= pad; v1 += pad;
  const X = (t) => L + (W - L - R) * (t1 > t0 ? (t - t0) / (t1 - t0) : 0), Y = (v) => T + (H - T - B) * (1 - (v - v0) / (v1 - v0));
  let g = '';
  for (let k = 0; k <= 4; k++) {
    const v = v0 + (v1 - v0) * k / 4, t = t0 + (t1 - t0) * k / 4;
    g += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="#e7e7e7"/>
      <text x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end" fill="#666" font-size="11">${v.toFixed(2)}</text>
      <text x="${X(t).toFixed(1)}" y="${H - 14}" text-anchor="middle" fill="#666" font-size="11">${(t * 1e9).toFixed(2)}</text>`;
  }
  const lines = ser.slice().reverse().map((l) => {
    const [t, v] = e.waves[l.key];
    const pts = t.map((x, i) => `${X(x).toFixed(1)},${Y(v[i]).toFixed(1)}`).join(' ');
    return `<polyline points="${pts}" fill="none" stroke="${col[l.key]}" stroke-width="2" stroke-linejoin="round"><title>${esc(l.label)}: ${esc(e.nodes[l.key] || '')}</title></polyline>`;
  }).join('');
  return `<figure><svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:${W}px;background:#fff">${g}${lines}
      <text x="${W - R}" y="${H - 2}" text-anchor="end" fill="#666" font-size="11">time (ns) · V</text></svg>
    <figcaption><b>${esc(e.name)}</b> · ${ser.map((l) => `<span style="color:${col[l.key]}">■</span> ${esc(l.label)} <span class="muted">(${esc(e.nodes[l.key] || '')})</span>`).join(' · ')}</figcaption></figure>`;
}

function wfFigures(r, cap) {                          // block mode: the waterfall + neighbour panels of the run
  const w = (r.waves || [])[0] || {};
  if (!w.waterfall) return w.note ? `<h3>Waveforms</h3><p class="muted">${esc(w.note)}</p>` : '';
  let h = `<h3>Waveforms</h3><figure><div class="wf" data-src="${esc(w.waterfall)}"><img src="${fileUrl(w.waterfall)}" alt="waterfall"></div>
    <figcaption>${esc(cap)}${w.note ? ' · ' + esc(w.note) : ''} · click an underlined net or "stage K" for explain / what-if / prompt ·
    <a href="${fileUrl(w.waterfall)}" target="_blank">open</a></figcaption></figure>`;
  if (w.neighbours) h += `<details><summary>coupled nets that move (neighbour panels)</summary><figure><img src="${fileUrl(w.neighbours)}" alt="neighbours"></figure></details>`;
  return h;
}

// P3: the waterfall SVG inline; nets that are path stages (and the "stage K" labels) open the action menu
async function hotWaterfalls(cfg) {
  const boxes = [...document.querySelectorAll('#results .wf[data-src]')];   // Run tab only (not the Explain schematic)
  if (!boxes.length) return;
  let st;
  try { st = await getStages(cfg); } catch (e) { return; }
  const byNet = {}, byK = {};
  for (const s of st.stages || []) { byNet[String(s.net).toUpperCase()] = s; byK[s.stage] = s; }
  for (const b of boxes) {
    let svg;
    try { svg = await (await fetch(fileUrl(b.dataset.src))).text(); } catch (e) { continue; }
    if (!svg.includes('<svg')) continue;
    b.innerHTML = safeSvg(svg);
    zoomable(b);
    b.querySelectorAll('text').forEach((tx) => {
      const s = ((tx.firstChild && tx.firstChild.nodeType === 3) ? tx.firstChild.nodeValue : '').trim();  // not the <title> inside
      const m = s.match(/^stage (\d+)$/);
      const hit = m ? byK[+m[1]] : byNet[s.toUpperCase()];
      if (!hit) return;
      tx.classList.add('hot');
      tx.addEventListener('click', (e) => { e.stopPropagation(); stageMenu(e, cfg, hit); });
    });
  }
}

// zoom / pan for an inline drawing: Ctrl + wheel zooms around the mouse, drag pans, buttons fit / 100 % / + / -,
// double-click toggles fit / 100 %. Clicks on labels still work (a drag never counts as a click).
function zoomable(box) {
  const svg = box.querySelector('svg');
  if (!svg || box.dataset.zoom) return;
  box.dataset.zoom = '1';
  const vb = svg.viewBox && svg.viewBox.baseVal;
  const natW = (vb && vb.width) || parseFloat(svg.getAttribute('width')) || svg.getBoundingClientRect().width || 1000;
  const natH = (vb && vb.height) || parseFloat(svg.getAttribute('height')) || natW * 0.5;
  if (!svg.getAttribute('viewBox')) svg.setAttribute('viewBox', `0 0 ${natW} ${natH}`);
  svg.removeAttribute('width'); svg.removeAttribute('height');
  const view = document.createElement('div');
  view.className = 'zview';
  box.insertBefore(view, svg); view.appendChild(svg);
  const bar = document.createElement('div');
  bar.className = 'zbar';
  bar.innerHTML = `<button data-z="fit" title="fit the width">fit</button><button data-z="1" title="the drawing at its own size">100 %</button>
    <button data-z="in" title="zoom in (or Ctrl + wheel)">+</button><button data-z="out" title="zoom out">−</button>
    <span class="zpct"></span><span class="muted">Ctrl + wheel: zoom · drag: pan · double-click: fit / 100 %</span>`;
  box.insertBefore(bar, view);
  let scale = 0;                                       // 0 = fit the width
  const fitScale = () => Math.max(0.05, (view.clientWidth - 2) / natW);
  const cur = () => scale || fitScale();
  const apply = (s, cx, cy) => {                     // cx, cy: the point of the view that stays put
    const old = cur();
    scale = s;
    const k = cur() / old;
    const ax = cx === undefined ? view.clientWidth / 2 : cx, ay = cy === undefined ? view.clientHeight / 2 : cy;
    const sx = view.scrollLeft, sy = view.scrollTop;
    svg.style.width = (natW * cur()) + 'px'; svg.style.height = (natH * cur()) + 'px';
    svg.style.maxWidth = 'none';
    view.scrollLeft = (sx + ax) * k - ax; view.scrollTop = (sy + ay) * k - ay;
    bar.querySelector('.zpct').textContent = scale ? Math.round(cur() * 100) + ' %' : 'fit';
  };
  apply(0);
  box.zoomTo = (s, el) => {                             // zoom to s and center el (an element of the drawing)
    apply(s);
    const r = el.getBoundingClientRect(), v = view.getBoundingClientRect();
    view.scrollLeft += (r.left + r.width / 2) - (v.left + v.width / 2);
    view.scrollTop += (r.top + r.height / 2) - (v.top + v.height / 2);
  };
  bar.onclick = (e) => {
    const z = e.target.dataset && e.target.dataset.z;
    if (!z) return;
    if (z === 'fit') apply(0);
    else if (z === '1') apply(1);
    else apply(Math.min(8, Math.max(0.05, cur() * (z === 'in' ? 1.25 : 0.8))));
  };
  view.addEventListener('wheel', (e) => {
    if (!e.ctrlKey) return;                            // the plain wheel still scrolls
    e.preventDefault();
    const r = view.getBoundingClientRect();
    apply(Math.min(8, Math.max(0.05, cur() * (e.deltaY < 0 ? 1.15 : 1 / 1.15))), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  view.addEventListener('dblclick', (e) => {
    if (e.target.closest('text.hot')) return;
    const r = view.getBoundingClientRect();
    apply(scale ? 0 : 1, e.clientX - r.left, e.clientY - r.top);
  });
  let drag = null;
  view.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, sx: view.scrollLeft, sy: view.scrollTop, moved: false };
  });
  window.addEventListener('mousemove', (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) { drag.moved = true; view.classList.add('panning'); }
    if (drag.moved) { view.scrollLeft = drag.sx - dx; view.scrollTop = drag.sy - dy; e.preventDefault(); }
  });
  window.addEventListener('mouseup', () => {
    if (drag && drag.moved) {                          // the click that ends a drag is not a click on a label
      const stop = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
      view.addEventListener('click', stop, { capture: true, once: true });
      setTimeout(() => view.removeEventListener('click', stop, { capture: true }), 0);
    }
    drag = null; view.classList.remove('panning');
  });
  window.addEventListener('resize', () => { if (!scale) apply(0); });
}

async function getStages(cfg, fresh) {
  if (!fresh && S.stages[cfg]) return S.stages[cfg];
  const st = await api('/api/stages?config=' + enc(cfg));
  if ((st.stages || []).length) S.stages[cfg] = st;
  return st;
}

// ------------------------------------------------------------------ action menu (P3)
const isPicked = (s) => S.picks.some((p) => (s.input ? (p.stage === null && p.net === s.net) : p.stage === s.stage));
const tagOf = (s) => (s.input ? `net ${s.net}` : `stage ${s.stage}`);
function stageAction(cfg, s, a) {
  if (a === 'er' || a === 'ep' || a === 'eq') explainJob(cfg, s, { er: 'reduced', ep: 'polygon', eq: 'pi' }[a]);
  if (a === 'wi') { showTab('whatif').then(() => pasteChange(changeTemplate(s), s.input ? `net_${s.net.replace(/[^A-Za-z0-9_]+/g, '_')}_change` : `stage${s.stage}_change`)); }
  if (a === 'pr') togglePick(s);
  if (a === 'ww') watchWave(cfg, s);
}

// "Watch waveform": the Run tab, the net's row in the waterfall (zoomed to, framed in red) and its monitor: chart
// when it is watched; a net the run did not record: say so and copy a monitor: line for it
async function watchWave(cfg, s) {
  const U = String(s.net).toUpperCase();
  await showTab('run');
  const t0 = Date.now();
  const ready = () => {
    const res = $('#results');
    if (!res || !res.innerHTML.trim()) return false;
    const wfOk = !res.querySelector('.wf[data-src]') || res.querySelector('.wf svg');
    const monOk = !res.querySelector('.mon[data-src]') || res.querySelector('.mon table, .mon .err');
    return wfOk && monOk;
  };
  while (!ready() && Date.now() - t0 < 8000) await new Promise((r) => setTimeout(r, 150));
  const res = $('#results');
  if (!res || !res.innerHTML.trim()) return flash('no run of this config yet: run it first');
  let found = null;
  const mrow = [...res.querySelectorAll('.mon tr[data-row]')].find((r) => r.dataset.row.toUpperCase() === U);
  if (mrow) {                                          // watched on every level: show its chart
    const box = mrow.closest('.mon');                  // before the click: the click draws the table anew
    mrow.click();
    const fig = box && box.querySelector('figure');
    if (fig) { found = fig; fig.classList.add('wmarkfig'); setTimeout(() => fig.classList.remove('wmarkfig'), 4000); }
  }
  for (const box of res.querySelectorAll('.wf[data-src]')) {
    const svg = box.querySelector('svg');
    if (!svg) continue;
    const labels = [...svg.querySelectorAll('text')].filter((tx) => tx.getAttribute('x') === '10' && tx.querySelector('title'));
    const tx = labels.find((x) => x.querySelector('title').textContent.trim().toUpperCase() === U);
    if (!tx) continue;
    svg.querySelectorAll('.wmark').forEach((x) => x.remove());
    const ys = labels.map((x) => +x.getAttribute('y')).sort((a, b) => a - b);
    const gaps = ys.slice(1).map((y, i) => y - ys[i]).filter((d) => d > 0).sort((a, b) => a - b);
    const rh = gaps.length ? gaps[Math.floor(gaps.length / 2)] : 34;
    const vb = svg.viewBox.baseVal;
    const r = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
    r.setAttribute('class', 'wmark');
    r.setAttribute('x', '1'); r.setAttribute('y', String(+tx.getAttribute('y') - rh / 2 - 4));
    r.setAttribute('width', String((vb && vb.width ? vb.width : 1000) - 2)); r.setAttribute('height', String(rh));
    r.setAttribute('fill', 'rgba(232,58,58,0.08)'); r.setAttribute('stroke', '#e83a3a'); r.setAttribute('stroke-width', '2');
    svg.appendChild(r);
    box.scrollIntoView({ block: 'center' });
    if (box.zoomTo) box.zoomTo(1, r);
    const view = box.querySelector('.zview');
    if (view) view.scrollLeft = 0;                       // the net names are on the left
    found = found || box;
    break;
  }
  if (found) {
    if (!found.closest('.wf')) found.scrollIntoView({ block: 'center' });
    const wm = res.querySelector('.wmark');
    return flash(`${s.net}: ` + [wm ? 'its waterfall row (red frame)' : '', mrow ? (wm ? 'its monitor chart below (every level)' : 'its monitor chart (every level)') : '']
      .filter(Boolean).join(' · '), 4000);
  }
  const line = `monitor: [${/[:\s]/.test(s.net) ? '"' + s.net + '"' : s.net}]`;
  try { await navigator.clipboard.writeText(line); } catch (e) { /* no clipboard: the message shows the line */ }
  flash(`${s.net} is not in this run's waveforms (the waterfall shows nets that switch; monitor: watches chosen ones). `
    + `Copied: ${line} : add it to the yaml and run again`, 7000);
}
function stageMenu(e, cfg, s) {
  const m = $('#popmenu');
  const picked = isPicked(s);
  m.innerHTML = `<div class="h">${s.input ? 'net' : 'stage ' + s.stage + ' ·'} ${esc(s.net)}</div>
    <div class="i" data-a="er">Explain, reduced level</div>
    <div class="i" data-a="ep">Explain, polygon level (shapes + drawing)</div>
    ${isBlock(cfg) ? '' : '<div class="i" data-a="eq">Explain, simplest level (pi: C1-R-C2)</div>'}
    <div class="i" data-a="ww">Watch waveform (Run tab: zoom to it and mark it)</div>
    <div class="i" data-a="wi">New what-if on this ${s.input ? 'net' : 'stage'}…</div>
    <div class="i" data-a="pr">${picked ? 'Remove from' : 'Add to'} the LLM prompt</div>`;
  m.style.left = Math.min(e.pageX, window.innerWidth - 260) + 'px';
  m.style.top = e.pageY + 'px';
  m.classList.remove('hidden');
  m.querySelectorAll('.i').forEach((d) => (d.onclick = () => {
    hideMenu();
    stageAction(cfg, s, d.dataset.a);
  }));
}
function hideMenu() { const m = $('#popmenu'); if (m) m.classList.add('hidden'); }
document.addEventListener('click', (e) => { if (!e.target.closest('#popmenu')) hideMenu(); });

function togglePick(s) {
  const i = S.picks.findIndex((p) => (s.input ? (p.stage === null && p.net === s.net) : p.stage === s.stage));
  if (i >= 0) S.picks.splice(i, 1); else S.picks.push({ stage: s.input ? null : s.stage, net: s.net });
  S.picks.sort((a, b) => (a.stage ?? -1) - (b.stage ?? -1));
  document.querySelectorAll('tr[data-stage]').forEach((r) => r.classList.toggle('pick', S.picks.some((p) => p.stage === +r.dataset.stage)));
  document.querySelectorAll('tr[data-input]').forEach((r) => r.classList.toggle('pick', S.picks.some((p) => p.stage === null && p.net === r.dataset.input)));
  if (S.tab === 'prompt') renderPicks();
  flash(i >= 0 ? `${tagOf(s)} removed from the prompt` : `${tagOf(s)} added to the LLM prompt (${S.picks.length} selected)`);
}

function flash(msg, ms) {
  let f = $('#flash');
  if (!f) { f = document.createElement('div'); f.id = 'flash'; f.className = 'flash'; document.body.appendChild(f); }
  f.textContent = msg; f.classList.add('on');
  clearTimeout(f._t); f._t = setTimeout(() => f.classList.remove('on'), ms || 2200);
}

function changeTemplate(s) {
  if (s.input) {
    return `# file: net_${s.net.replace(/[^A-Za-z0-9_]+/g, '_')}_change
# question: <what do you want to know about net ${s.net}?>
# names: from \`explain --net ${s.net}\` (Explain tab: the net's row or "any net by name"); polygon shapes from --mode polygon
mode: reduced                      # polygon | reduced
scope: {net: ${s.net}}
scale:
  - {layers: {M2.R: 0.8}}          # e.g. 20 % less M2 resistance on this net
sim: true
`;
  }
  return `# file: stage${s.stage}_change
# question: <what do you want to know about stage ${s.stage} (${s.net})?>
# names: from \`explain --stage ${s.stage}\` (Explain tab); polygon shapes from --mode polygon, pi elements from --mode pi
mode: reduced                      # polygon | reduced | pi (simplest: R_<NET>_pi, C_<NET>_drv_pi, C_<NET>_rx_pi)
scope: {stage: ${s.stage}}
scale:
  - {layers: {M2.R: 0.8}}          # e.g. 20 % less M2 resistance on this net
sim: true
`;
}

async function explainJob(cfg, s, mode) {
  if (typeof s !== 'object') s = { stage: s };
  try {
    const j = await api('/api/jobs', s.input ? { kind: 'explain', config: cfg, net: s.net, mode, label: `explain net ${s.net} ${mode}` }
      : { kind: 'explain', config: cfg, stage: s.stage, mode, label: `explain stage ${s.stage} ${mode}` });
    watch(j.id, j);
    window.scrollTo(0, 0);
  } catch (e) { flash(e.message); }
}

// ------------------------------------------------------------------ pasted YAML: one box, a switch for what it is
// run config (P1) -> configs/<name>.yaml ; what-if change file (P2) -> configs/whatif/gui/<time>_<name>.yaml
function kindSwitch(kind) {
  return `<div class="switch" id="kindsw">
    <button data-k="config" class="${kind === 'config' ? 'on' : ''}">Run config (Run tab)</button>
    <button data-k="whatif" class="${kind === 'whatif' ? 'on' : ''}">What-if change file (What-if tab)</button></div>`;
}
function bindSwitch(kind) {
  document.querySelectorAll('#kindsw button').forEach((b) => (b.onclick = () => {
    if (b.dataset.k === kind) return;
    const text = $('#ptext').value, name = $('#pname').value.replace(/\.ya?ml$/, '');
    if (b.dataset.k === 'config') { showTab('run'); renderPaste(text, name); }
    else { showTab('whatif').then(() => pasteChange(text, name)); }
  }));
}

// a name for the file from the pasted text: run config -> its name: key; change file -> "# file:" comment, else
// the "# question:" comment shortened. Only fills an empty box (or one it filled itself), never a typed name.
function guessName(kind, text) {
  const body = (text.match(/```(?:ya?ml)?[ \t]*\n([\s\S]*?)```/) || [null, text])[1];
  const slug = (s) => s.toLowerCase().replace(/[^a-z0-9.]+/g, '_').replace(/^_+|_+$/g, '').split('_').slice(0, 7).join('_').slice(0, 48);
  if (kind === 'config') {
    const m = body.match(/^name:\s*['"]?([A-Za-z0-9_.-]+)/m);
    return m ? m[1] : '';
  }
  const f = body.match(/^#\s*file:\s*([A-Za-z0-9_.-]+)/m);
  if (f) return f[1].replace(/\.ya?ml$/, '');
  const q = body.match(/^#\s*question:\s*(.+)$/m);
  return q ? slug(q[1]) : '';
}
function bindAutoName(kind) {
  const nm = $('#pname'), ta = $('#ptext');
  let auto = !nm.value;
  nm.addEventListener('input', () => { auto = !nm.value; });
  const fill = () => { if (!auto) return; const g = guessName(kind, ta.value); if (g) nm.value = g; };
  ta.addEventListener('input', fill);
  fill();
}

// an LLM answer with no YAML, only numbered questions (the prompt tells it to ask when a fact is missing)
const asksQuestions = (t) => !/^\s*[A-Za-z_]+\s*:/m.test(t) && (t.match(/^\s*\d+[.)].*\?\s*$/gm) || []).length >= 1;

// an LLM answer usually wraps the YAML in a ``` block: keep only that block
function unfence() {
  const ta = $('#ptext');
  const m = ta.value.match(/```(?:ya?ml)?[ \t]*\n([\s\S]*?)```/);
  if (!m) return '';
  ta.value = m[1];
  return 'Kept only the ```yaml block of the pasted answer (the text around it was dropped).';
}

function renderPaste(text, name) {
  S.sel = null;
  document.querySelectorAll('.cfg').forEach((d) => d.classList.remove('on'));
  $('#newcfg').classList.add('on');
  setHash();
  $('#results').innerHTML = '';
  $('#cfgcard').innerHTML = `
    <h2>New YAML</h2>${kindSwitch('config')}
    <p class="muted">Paste a <b>run config</b> (e.g. copied from an LLM window; a \`\`\`yaml block is taken out of the
      answer). <b>Check</b> runs the tool's own config loader on it, as if it were saved in <code>configs/</code>; relative
      paths are resolved from there. <b>Save</b> writes <code>configs/&lt;file name&gt;</code> (never overwrites) and logs it
      in <code>cmd.log</code>.</p>
    <div class="row"><label>file name <input class="txt" id="pname" value="${esc(name || '')}" placeholder="filled from the name: key"></label>
      <button class="mini" id="pblock" title="a block-mode config: whole netlist + your own testbench with .measure lines">block config template</button></div>
    <textarea class="yaml" id="ptext" spellcheck="false" placeholder="name: ...&#10;input: {netlist: ../inputs/..., top: ..., cdl: ...}&#10;...">${esc(text || '')}</textarea>
    <div class="row"><button class="sec" id="pcheck">Check</button><button class="btn" id="psave" disabled>Save</button>
      <span class="muted" id="pnote">Check first; Save is enabled when the check passes.</span></div>
    <div id="pres"></div>`;
  bindSwitch('config');
  bindAutoName('config');
  $('#pblock').onclick = () => {
    if ($('#ptext').value.trim() && !confirm('Replace the text in the box with the block-mode template?')) return;
    $('#ptext').value = BLOCK_TEMPLATE; $('#ptext').dispatchEvent(new Event('input'));
    if (!$('#pname').value) $('#pname').value = 'my_block.yaml';
  };
  let checked = null;
  const invalidate = () => { checked = null; $('#psave').disabled = true; };
  $('#pname').oninput = invalidate; $('#ptext').oninput = invalidate;
  $('#pcheck').onclick = async () => {
    const note = unfence();
    if (!note && asksQuestions($('#ptext').value)) {
      $('#pres').innerHTML = `<div class="errbox">This answer has no YAML: the LLM is asking you questions (it needs facts
        the request did not give: testbench, supply rails, start state ...). Answer them in the LLM window, then paste
        the YAML it writes.</div>`;
      return;
    }
    const body = { name: $('#pname').value, text: $('#ptext').value };
    let r;
    try { r = await api('/api/config/check', body); } catch (e) { $('#pres').innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
    showCheck(r);
    if (note) $('#pres').insertAdjacentHTML('afterbegin', `<div class="muted">${esc(note)}</div>`);
    if (!r.ok && r.error && !/file name/.test(r.error)) {
      $('#pres').insertAdjacentHTML('beforeend', '<div class="row"><button class="sec" id="cfix">Build a fix prompt for the LLM</button></div>');
      $('#cfix').onclick = () => fixPrompt(S.lastSel, 'config', body.text, r.error);
    }
    const exists = (r.warnings || []).some((w) => w.includes('already exists'));
    checked = r.ok && !exists ? body : null;
    $('#psave').disabled = !checked;
  };
  $('#psave').onclick = async () => {
    if (!checked) return;
    const r = await api('/api/config/save', checked);
    if (!r.ok) { showCheck(r); return; }
    await loadProject(false);
    select(r.path);
  };
}

const BLOCK_TEMPLATE = `# block mode: the whole netlist is reduced; your testbench runs on every level and its .measure
# results are compared with the full DSPF (docs/BLOCK_MODE.md). Paths are relative to configs/.
name: my_block
mode: block
input:
  netlist: ../inputs/MYBLOCK.dspf
  cdl: ../inputs/MYBLOCK.cdl          # optional: the cdl level (no parasitics, info only)
  top: MYBLOCK
testbench: ../inputs/tb_myblock.sp    # must contain .include "{NETLIST}" and .measure lines
supplies: [VDD, VSS]                  # rail names (the testbench drives them)
reduce:
  tol: 0.3
levels:
  polygon: {netlist: true, sim: true}
  reduced: {netlist: true, sim: true}
  cdl:     {sim: false}
# init:                               # optional start state (latches, flops, state machines)
#   instance: XDUT                    # the block's instance name in the testbench
#   mode: nodeset
#   nets: {XF1/SH: 0.5, XF1/SS: 0}    # DSPF net names, volts
verify:
  target: 0.05                        # every measure within 5 % of the full DSPF
  # abs: {glitch: 10m}                # measures judged on the difference instead (logic levels, glitches)
simulator: {includes: [], temp: 25, jobs: 2}
output_dir: ../runs/{name}
`;

function showCheck(r) {
  let h = r.ok ? '<div class="okbox">✔ The config loads.</div>' : `<div class="errbox">✘ ${esc(r.error || 'not valid')}</div>`;
  if (r.warnings && r.warnings.length) h += '<ul class="msgs">' + r.warnings.map((w) => `<li class="warn">${esc(w)}</li>`).join('') + '</ul>';
  if (r.info) {
    const i = r.info;
    const blk = (i.events || []).length === 1 && i.events[0] === 'block';
    h += `<div class="kv"><div>name</div><div>${esc(i.name)}</div>${blk ? `<div>mode</div><div>block · testbench ${esc(i.trigger.replace(/^block: /, ''))}</div>`
      : `<div>trigger</div><div>${esc(i.trigger)}</div>`}
      ${blk ? '' : `<div>events</div><div>${esc(i.events.join(', '))}</div><div>static pins</div><div>${esc(i.static) || '<span class="muted">none</span>'}</div>`}
      <div>output</div><div><code>${esc(i.output_dir)}</code></div></div>`;
  }
  $('#pres').innerHTML = h;
}

// ------------------------------------------------------------------ Explain tab (P2)
const noCfg = (box) => { box.innerHTML = card('<p class="muted">Pick a run config on the left.</p>'); };
const num = (v, d) => (v === null || v === undefined || v === '' ? '' : (+v).toFixed(d));

async function renderExplain(cfg) {
  const box = $('#tab-explain');
  if (!cfg) return noCfg(box);
  box.innerHTML = card(`<h2>Explain · ${esc(cfg)}</h2><p class="muted">reading the stage list…</p>`);
  let st;
  try { st = await getStages(cfg); } catch (e) { box.innerHTML = card(`<p class="err">${esc(e.message)}</p>`); return; }
  if (S.tab !== 'explain' || (S.sel || S.lastSel) !== cfg) return;
  if (!(st.stages || []).length) {
    box.innerHTML = card(`<h2>Explain · ${esc(cfg)}</h2><p class="muted">${esc(st.error || 'no stages')}</p>`); return;
  }
  const mx = (k) => Math.max(1e-12, ...st.stages.map((s) => +s[k] || 0));
  const mR = mx('R'), mC = mx('Cg'), mCc = mx('Cc');
  const bar = (v, m, cls) => (v === null || v === undefined ? '' : `<span class="bar ${cls}" style="width:${Math.round(48 * (+v || 0) / m)}px"></span>`);
  const stageNets = new Set(st.stages.map((s) => String(s.net).toUpperCase()));
  const ins = (st.inputs || []).filter((n) => !stageNets.has(String(n).toUpperCase()));
  const fhead = (g, label, n, note) => `<tr class="grp fold" data-fold="${g}" title="click to show / hide these ${n} rows"><td colspan="9">`
    + `<span class="farr"></span> <b>${label}</b> <span class="muted">(${n})${note ? ' ' + note : ''}</span></td></tr>`;
  const inRows = ins.length ? fhead('in', 'inputs', ins.length, 'nets driven from outside: a port feeding gates only · click a row for explain / what-if / prompt')
    + ins.map((n) => `<tr data-g="in" class="click${isPicked({ input: true, net: n }) ? ' pick' : ''}" data-input="${esc(n)}"><td class="muted">in</td><td><b>${esc(n)}</b></td><td class="muted">port</td>
      <td colspan="5"></td><td><div class="acts"><button class="mini" data-a="ep">polygon</button><button class="mini" data-a="er">reduced</button>
        ${isBlock(cfg) ? '' : '<button class="mini" data-a="eq">pi</button>'}<button class="mini" data-a="wi">what-if</button><button class="mini" data-a="pr">± prompt</button></div></td></tr>`).join('')
    + fhead('st', 'stages', st.stages.length, '') : '';
  const rows = st.stages.map((s) => `<tr data-g="st" class="click${S.picks.some((p) => p.stage === s.stage) ? ' pick' : ''}" data-stage="${s.stage}">
      <td>${s.stage}</td><td><b>${esc(s.net)}</b></td><td>${esc(s.cell || s.driver || '')}</td>
      <td class="n">${bar(s.R, mR, 'r')}${num(s.R, 1)}</td><td class="n">${s.Rt === null || s.Rt === undefined ? '<span class="muted">—</span>' : num(s.Rt, 1)}</td>
      <td class="n">${bar(s.Cg, mC, 'c')}${num(s.Cg, 3)}</td>
      <td class="n">${bar(s.Cc, mCc, 'cc')}${num(s.Cc, 3)}</td><td class="n">${esc(s.n ?? '')}</td>
      <td><div class="acts"><button class="mini" data-a="ep">polygon</button><button class="mini" data-a="er">reduced</button>
          ${isBlock(cfg) ? '' : '<button class="mini" data-a="eq" title="simplest level: one C1-R-C2">pi</button>'}
          <button class="mini" data-a="wi">what-if</button><button class="mini" data-a="pr" title="add to / remove from the LLM prompt">± prompt</button></div></td></tr>`).join('');
  box.innerHTML = card(`<h2>Explain · ${esc(cfg)}</h2>
    <p class="muted">${isBlock(cfg) ? 'Stages of the block (whole netlist): stage K = the output net of the K-th cell, cells in logic-depth order from the inputs (loops cut at flip-flops / latches); input nets: explain --net NAME.'
      : `Stages of the event path${st.event ? ' (event ' + esc(st.event) + ')' : ''}: stage K = the net after the K-th path cell.`}
      <b>reduced</b> = which original layers / DSPF lines make up each reduced R and C; <b>polygon</b> = the shape chain with a
      layout drawing. Each runs <code>explain --stage K</code> as a job and writes a page. Click a row for the same menu as on the waterfall.</p>
    <table class="wide"><tr><th>stage</th><th>net</th><th>driver</th><th class="n" title="driver to the farthest receiver">R max (ohm)</th>
      <th class="n" title="every reduced R on the net, summed">R total (ohm)</th><th class="n">Cg (fF)</th>
      <th class="n">Cc (fF)</th><th class="n">elements</th><th></th></tr>${inRows}${rows}</table>
    <div style="display:flex;gap:6px;align-items:center;margin-top:8px"><span class="muted">any net by name:</span>
      <input id="exnet" type="text" placeholder="e.g. CLK or XFF0/PD1" style="width:220px">
      <button class="mini" id="exnetgo">actions…</button></div>
    <p class="muted" style="margin:6px 0 0">R max = driver → farthest receiver; R total = every reduced R on the net, summed${st.stages.some((s) => s.Rt === null || s.Rt === undefined) ? ' (—: run made before this column existed; run it again)' : ''}.</p>
    ${st.schematic ? `<h3>Reduced netlist, gate level (tol ${esc(st.schematic.tol)})</h3>
      <figure><div class="wf sch" data-src="${esc(st.schematic.svg)}"><img src="${fileUrl(st.schematic.svg)}" alt="reduced schematic"></div>
      <figcaption>click a net label (e.g. <code>CK [s1]</code>) or a cell name for explain / what-if / prompt · per net: R driver → farthest path receiver, total ground C, explicit Cc ·
        <a href="${fileUrl(st.schematic.page)}" target="_blank">open the full page</a> (with the transistor-level cell pages)</figcaption></figure>` : ''}`)
    + `<div id="hist"></div>`;
  // folding: inputs start folded, stages open (folded too when over 40); the choice is kept per config in this browser
  const fkey = (g) => `pexreduce.fold.${cfg}.${g}`;
  const fdef = { in: true, st: st.stages.length > 40 };
  const fset = (g, closed) => {
    box.querySelectorAll(`tr[data-g="${g}"]`).forEach((r) => { r.style.display = closed ? 'none' : ''; });
    const h = box.querySelector(`tr[data-fold="${g}"] .farr`);
    if (h) h.textContent = closed ? '▸' : '▾';
  };
  box.querySelectorAll('tr[data-fold]').forEach((h) => {
    const g = h.dataset.fold;
    let closed = fdef[g];
    try { const v = localStorage.getItem(fkey(g)); if (v !== null) closed = v === '1'; } catch (e) { /* private mode */ }
    fset(g, closed);
    h.onclick = () => {
      closed = box.querySelector(`tr[data-g="${g}"]`).style.display !== 'none';
      fset(g, closed);
      try { localStorage.setItem(fkey(g), closed ? '1' : '0'); } catch (e) { /* private mode */ }
    };
  });
  const netAct = (e, n) => { e.stopPropagation(); stageMenu(e, cfg, { input: true, net: n, stage: null }); };
  box.querySelectorAll('tr[data-input]').forEach((r) => {
    const it = { input: true, net: r.dataset.input, stage: null };
    r.onclick = (e) => {
      const a = e.target.dataset && e.target.dataset.a;
      if (!a) return netAct(e, it.net);
      e.stopPropagation();
      stageAction(cfg, it, a);
    };
  });
  const go = (e) => { const n = $('#exnet').value.trim(); if (n) netAct(e, n); };
  $('#exnetgo').onclick = go;
  $('#exnet').onkeydown = (e) => { if (e.key === 'Enter') { const r = $('#exnetgo').getBoundingClientRect(); go({ stopPropagation() {}, pageX: r.left + window.scrollX, pageY: r.bottom + window.scrollY }); } };
  box.querySelectorAll('tr[data-stage]').forEach((r) => {
    const s = st.stages.find((x) => x.stage === +r.dataset.stage);
    r.onclick = (e) => {
      const a = e.target.dataset && e.target.dataset.a;
      if (!a) { e.stopPropagation(); return stageMenu(e, cfg, s); }
      e.stopPropagation();
      stageAction(cfg, s, a);
    };
  });
  renderHistory(cfg, 'explain');
  hotSchematic(cfg, st);
}

// the reduced schematic coloured by how often each net flips in the run (50 % crossings over the simulation):
// blue <= still, red >= hot (a count or % of the largest count), black between. The thresholds come from the yaml
// (emit.schematic.flips); the two fields in the caption override them here (kept per config in this browser).
async function colourSchematic(b, sch, cfg) {
  const cap = b.closest('figure') && b.closest('figure').querySelector('figcaption');
  const note = (h) => { if (cap) { cap.querySelector('.togk')?.remove(); cap.insertAdjacentHTML('afterbegin', `<div class="togk">${h}</div>`); } };
  if (!sch.toggling) return note('<span class="muted">colours: no switching data in this run (run it again)</span>');
  let d;
  try { d = await (await fetch(fileUrl(sch.toggling))).json(); } catch (e) { return; }
  const fl = {};
  if (d.flips) for (const [k, v] of Object.entries(d.flips)) fl[k.toUpperCase()] = +v;
  else (d.toggling || []).forEach((x) => { fl[String(x).toUpperCase()] = 1; });     // an older file: switched or not
  const groups = [...b.querySelectorAll('g[data-net]')];
  if (!groups.length) return note('<span class="muted">colours: schematic drawn before net tags (run with --rerun netlists)</span>');
  const yaml = sch.flips || { still: 0, hot: '50%' };
  const okey = `pexreduce.flips.${cfg}`;
  let over = null;
  try { over = JSON.parse(localStorage.getItem(okey) || 'null'); } catch (e) { over = null; }
  const mx = Math.max(0, ...groups.map((g) => fl[g.dataset.net.toUpperCase()] || 0));
  const paint = () => {
    const f = over || yaml;
    const still = Math.max(0, parseInt(f.still, 10) || 0);
    const h = String(f.hot).trim();
    const hot = Math.max(still + 1, h.endsWith('%') ? Math.ceil(mx * parseFloat(h) / 100) : parseInt(h, 10) || 1);
    const cnt = { still: 0, mid: 0, hot: 0 };
    groups.forEach((g) => {
      const k = g.dataset.net.toUpperCase();
      const c = !(k in fl) ? '' : fl[k] <= still ? 'still' : fl[k] >= hot ? 'hot' : 'mid';
      g.classList.remove('still', 'mid', 'hot');
      if (c) { g.classList.add(c); cnt[c]++; }
    });
    note(`<span style="color:#1f6fd1;font-weight:700">blue</span> = flips ≤ <input class="flv" data-k="still" value="${esc(f.still)}" size="3">
      (${cnt.still} nets) · <span style="color:#d22;font-weight:700">red</span> = flips ≥ <input class="flv" data-k="hot" value="${esc(f.hot)}" size="4">
      (= ${hot}, ${cnt.hot} nets; largest ${mx}) · <b>black</b> = between (${cnt.mid}) · 50 % crossings in the run
      ${over ? '· <a href="#" class="flreset">reset to the yaml</a> (' + esc(yaml.still) + ', ' + esc(yaml.hot) + ')' : '<span class="muted">(from the yaml: emit.schematic.flips)</span>'}`);
    cap.querySelectorAll('.flv').forEach((x) => (x.onchange = () => {
      const v = { still: cap.querySelector('.flv[data-k="still"]').value.trim(), hot: cap.querySelector('.flv[data-k="hot"]').value.trim() };
      if (!/^\d+$/.test(v.still) || !/^(\d+|\d+(\.\d+)?%)$/.test(v.hot)) { flash('flips: blue ≤ a whole number; red ≥ a number or a share like 50%'); return paint(); }
      over = v;
      try { localStorage.setItem(okey, JSON.stringify(v)); } catch (e) { /* private mode */ }
      paint();
    }));
    const r = cap.querySelector('.flreset');
    if (r) r.onclick = (e) => { e.preventDefault(); over = null; try { localStorage.removeItem(okey); } catch (x) { /* */ } paint(); };
  };
  paint();
}

// P3 on the reduced schematic: net labels "NET [sK]" -> stage K; a cell label "XCB BUFx2" -> the stage that cell drives
async function hotSchematic(cfg, st) {
  const b = document.querySelector('.sch[data-src]');
  if (!b) return;
  let svg;
  try { svg = await (await fetch(fileUrl(b.dataset.src))).text(); } catch (e) { return; }
  if (!svg.includes('<svg') || S.tab !== 'explain') return;
  b.innerHTML = safeSvg(svg);
  zoomable(b);
  colourSchematic(b, st.schematic || {}, cfg);
  const byK = {}, byCell = {};
  const inSet = new Set((st.inputs || []).map((x) => String(x).toUpperCase()));
  for (const s of st.stages || []) { byK[s.stage] = s; if (s.cell) byCell[String(s.cell).toUpperCase()] = s; }
  b.querySelectorAll('text').forEach((tx) => {
    const s = ((tx.firstChild && tx.firstChild.nodeType === 3) ? tx.firstChild.nodeValue : tx.textContent).trim();
    const m = s.match(/\[s(\d+)\]\s*$/);
    let hit = m ? byK[+m[1]] : byCell[s.split(/\s+/)[0].toUpperCase()];
    const first = s.split(/\s+/)[0];
    const alias = (st.ports || {})[first] || (st.ports || {})[first.replace(/\s*\[.*$/, '')];   // internal: cut port -> its net
    if (!hit && !m && alias) hit = inSet.has(String(alias).toUpperCase()) ? { input: true, net: alias, stage: null }
      : (st.stages || []).find((x) => String(x.net).toUpperCase() === String(alias).toUpperCase());
    if (!hit && !m && inSet.has(first.toUpperCase())) hit = { input: true, net: first, stage: null };   // an input port label
    if (!hit) return;
    tx.classList.add('hot');
    tx.addEventListener('click', (e) => { e.stopPropagation(); stageMenu(e, cfg, hit); });
  });
}

async function renderHistory(cfg, kind) {
  const box = $('#hist');
  if (!box) return;
  let h;
  try { h = await api('/api/history?config=' + enc(cfg)); } catch (e) { return; }
  h = h.filter((x) => !kind || x.kind === kind);
  const groups = new Set(h.filter((x) => x.group_id).map((x) => x.group_id));
  h = h.filter((x) => !(x.group && groups.has(x.group)));          // shown inside their multi-case row
  const label = kind === 'whatif' ? 'what-if' : 'explain';
  const rows = h.slice(0, 60).map((x, i) => `<tr class="click" data-i="${i}"><td style="white-space:nowrap">${esc(x.time)}</td><td>${esc(x.mode || '')}</td>
      <td>${esc(x.what || '')}</td><td>${esc(x.changes || x.headline || '')}${x.changes && x.headline ? '<br><b>' + esc(x.headline) + '</b>' : ''}</td>
      <td style="white-space:nowrap">${x.rc ? '<span class="pill bad">exit ' + esc(x.rc) + '</span> ' : ''}${x.page ? `<a href="${fileUrl(x.page)}" target="_blank">open</a>` : ''}
        <button class="mini rm" data-i="${i}" title="move this result to the trash">remove</button></td></tr>
      <tr class="snap hidden" id="snap${i}"><td colspan="5"></td></tr>`).join('');
  box.innerHTML = card(`<div class="row" style="margin-top:0"><h3 style="margin:0">${kind === 'whatif' ? 'What-if' : 'Explain'} results of this run
      <span class="muted" style="font-weight:400">(newest first; click a row for a snapshot)</span></h3>
      ${h.length ? `<button class="ghost" id="clearall" style="margin-left:auto">Clear all (${h.length})</button>` : ''}</div>
    ${rows ? `<table><tr><th>time</th><th>level</th><th>scope</th><th>${kind === 'whatif' ? 'change · result' : 'headline'}</th><th>page</th></tr>${rows}</table>`
      : '<p class="muted">none yet</p>'}`);
  box.querySelectorAll('tr[data-i]').forEach((r) => (r.onclick = (e) => {
    if (e.target.closest('a, button')) return;
    const s = $('#snap' + r.dataset.i);
    if (s.classList.toggle('hidden')) return;
    s.firstElementChild.innerHTML = snapshot(h[+r.dataset.i]);
  }));
  box.querySelectorAll('button.rm').forEach((b) => (b.onclick = async () => {
    const x = h[+b.dataset.i];
    if (!confirm(`Move this ${label} result${x.cases ? ' (and its ' + x.cases.length + ' case pages)' : ''} to the trash?\n${x.time}  ${x.what || ''}\n${x.changes || x.headline || ''}`)) return;
    await removeThings({ what: 'calls', config: cfg, pages: [x.file] });
    renderHistory(cfg, kind);
  }));
  if ($('#clearall')) $('#clearall').onclick = async () => {
    if (!confirm(`Move ALL ${h.length} ${label} results of this run to the trash?\n(pages and their work folders; the trash can be emptied later)`)) return;
    await removeThings({ what: 'calls', config: cfg, kind });
    renderHistory(cfg, kind);
  };
}

// a snapshot of one explain / what-if result: headline, delay / slew change, main drawings, link to the page
function snapshot(x) {
  if (!x) return '';
  if (x.cases) return casesSnapshot(x);
  const m = x.metrics || {};
  const blk = x.event === 'block';                    // block: every .measure of your testbench, SI units
  const rows = Object.entries(m).filter(([k]) => blk || /delay|slew/.test(k)).map(([k, v]) => {
    const [b, w] = v;
    const f = (z) => (z == null ? 'failed' : blk ? fmtv(z) : (+z).toFixed(2));
    if (b == null || w == null) {                     // an old history row with a null (event-mode NaN): failed
      return `<tr><td>${esc(k)}</td><td class="n">${f(b)}</td><td class="n">${f(w)}</td><td class="n err">failed</td></tr>`;
    }
    const pc = b ? 100 * (w - b) / Math.abs(b) : 0;
    return `<tr><td>${esc(k)}</td><td class="n">${f(b)}</td><td class="n">${f(w)}</td>
      <td class="n" style="color:${pc > 0.05 ? 'var(--red)' : pc < -0.05 ? 'var(--good)' : 'inherit'}">${pc >= 0 ? '+' : ''}${pc.toFixed(2)} %</td></tr>`;
  }).join('') + Object.entries(x.failed || {}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="n">${v[0] == null ? 'failed' : fmtv(v[0])}</td>
      <td class="n err">failed</td><td class="err" style="font-size:12px">${esc(v[1] || '')}</td></tr>`).join('');
  const imgs = (x.images || []).slice(0, 2).map((p) => `<a href="${fileUrl(p)}" target="_blank" title="${esc(p.split('/').pop())}">
      <img class="thumb" src="${fileUrl(p)}" alt=""></a>`).join('');
  return `<div class="snapbox">${x.headline ? `<div><b>${esc(x.headline)}</b></div>` : ''}
    ${x.changes ? `<div class="muted">${esc(x.changes)}</div>` : ''}
    ${rows ? `<table class="mini"><tr><th>${blk ? 'measure (your testbench)' : 'metric (ps)'}</th><th class="n">base</th><th class="n">what-if</th><th class="n">change</th></tr>${rows}</table>` : ''}
    ${imgs ? `<div class="thumbs">${imgs}</div>` : ''}
    ${x.page ? `<div><a href="${fileUrl(x.page)}" target="_blank">open the full page</a></div>` : ''}</div>`;
}

function casesSnapshot(x) {
  const keys = [];
  const blk = x.event === 'block' || x.cases.some((c) => c.event === 'block');
  for (const c of x.cases) for (const k of [...Object.keys(c.metrics || {}), ...Object.keys(c.failed || {})]) if ((blk || /(delay|slew)_ps$/.test(k)) && !keys.includes(k)) keys.push(k);
  keys.sort((a, b) => /delay/.test(b) - /delay/.test(a));
  const pc = (v) => (v && v[0] ? 100 * (v[1] - v[0]) / Math.abs(v[0]) : null);
  const cell = (v) => { const p = pc(v); return p === null ? '<td></td>'
    : `<td class="n" style="color:${p > 0.05 ? 'var(--red)' : p < -0.05 ? 'var(--good)' : 'inherit'}">${p >= 0 ? '+' : ''}${p.toFixed(2)} %</td>`; };
  const rows = x.cases.map((c, i) => `<tr><td>${i + 1}</td><td><b>${esc(c.label)}</b></td>
      ${c.rc ? `<td colspan="${keys.length}"><span class="pill bad">failed</span> ${esc(c.headline || '')}</td>` : keys.map((k) => ((c.failed || {})[k]
        ? `<td class="n err" title="${esc(c.failed[k][1] || '')}">failed</td>` : cell((c.metrics || {})[k]))).join('')}
      <td>${c.page ? `<a href="${fileUrl(x.page.replace(/[^/]+$/, '') + c.page)}" target="_blank">open</a>` : ''}</td></tr>`).join('');
  return `<div class="snapbox"><div><b>${x.cases.length} cases</b>, simulated one after another, each against the same base</div>
    <table class="mini"><tr><th>#</th><th>case</th>${keys.map((k) => `<th class="n">${esc(k)}</th>`).join('')}<th>page</th></tr>${rows}</table>
    ${x.page ? `<div><a href="${fileUrl(x.page)}" target="_blank">open the summary page</a></div>` : ''}</div>`;
}

async function removeThings(body) {
  try {
    const r = await api('/api/delete', body);
    flash(body.what === 'trash' ? `trash emptied (${r.items || 0} item(s), ${r.mb || 0} MB)`
      : r.moved ? `moved ${r.moved} item(s) to ${r.trash}` : 'nothing to remove');
    loadTrash();
    return r;
  } catch (e) { alert(e.message); return null; }
}

async function loadTrash() {
  let t;
  try { t = await api('/api/trash'); } catch (e) { return; }
  $('#trash').innerHTML = t.items ? `${t.items} item(s), ${t.mb} MB <button class="mini" id="emptytrash">Empty trash</button>`
    : '<span class="muted">empty</span>';
  if ($('#emptytrash')) $('#emptytrash').onclick = async () => {
    if (!confirm(`Delete the trash for good? ${t.items} item(s), ${t.mb} MB. This cannot be undone.`)) return;
    await removeThings({ what: 'trash' });
  };
}

// ------------------------------------------------------------------ What-if tab (P2)
async function renderWhatif(cfg, keepPaste) {
  const box = $('#tab-whatif');
  if (!cfg) return noCfg(box);
  let files = [];
  try { files = await api('/api/changes?config=' + enc(cfg)); } catch (e) { /* shown empty */ }
  if (S.tab !== 'whatif') return;
  files.sort((a, b) => (b.mine - a.mine) || a.path.localeCompare(b.path));     // this design's files first
  const row = (f) => {
    const mine = f.mine;
    return `<tr class="click${S.whatifFile === f.path ? ' pick' : ''}" data-path="${esc(f.path)}"><td>${esc(f.group === '.' ? '' : f.group)}</td>
      <td><b>${esc(f.file)}</b>${mine ? ' <span class="pill ok">this design</span>' : ''}</td><td>${esc(f.question)}</td>
      <td>${f.protected ? '<span class="pill none" title="the demo needs this file">protected</span>'
        : '<button class="mini wdel1" title="move this change file to the trash (its results stay)">delete</button>'}</td></tr>`;
  };
  const head = '<tr><th>folder</th><th>file</th><th>question (header comment)</th><th></th></tr>';
  const mineRows = files.filter((f) => f.mine).map(row).join(''), other = files.filter((f) => !f.mine);
  const rows = (mineRows ? `<table>${head}${mineRows}</table>` : '<p class="muted">none for this design yet</p>')
    + (other.length ? `<details style="margin-top:8px"><summary>change files of other designs (${other.length})</summary>
        <table>${head}${other.map(row).join('')}</table></details>` : '');
  box.innerHTML = card(`<h2>What-if · ${esc(cfg)}</h2>
      <p class="muted">A change file says what to change (layer scale, element values, MOSFET parameters, inserts) inside a scope.
        <b>Check</b> runs <code>whatif --changes FILE --check</code>: the changed elements, MOSFETs changed and "outside the
        scope: 0", no simulation. <b>Simulate</b> runs it as written; the file needs <code>sim: true</code> (base vs what-if,
        same stimulus). Each call writes a page.</p>
      <div class="row" style="margin-top:0"><button class="sec" id="newchange">+ New change file (paste YAML)</button>
        <span class="muted">${isBlock(cfg) ? 'or click a stage in the Explain tab → "New what-if on this stage"; block mode: your testbench runs on base and changed netlists, the result is the change per measure'
          : 'or click a stage on the waterfall / in the Explain tab → "New what-if on this stage"'}</span></div>
      <div id="wipaste"></div><div id="wisel"></div>
      <div class="row"><h3 style="margin:0">Change files for this design <span class="muted" style="font-weight:400">(in <code>configs/whatif/</code>; click one)</span></h3>
        ${files.some((f) => f.mine && !f.protected) ? `<button class="mini" id="wdelall" title="move every change file of this design to the trash (examples the demo needs are kept)">remove all (${files.filter((f) => f.mine && !f.protected).length})</button>` : ''}</div>
      ${files.length ? rows : '<p class="muted">none yet</p>'}`) + `<div id="hist"></div>`;
  $('#newchange').onclick = () => pasteChange('', '');
  box.querySelectorAll('.wdel1').forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    const p = b.closest('tr').dataset.path;
    if (!confirm(`Move ${p} to the trash? (its results stay; remove them in the list below)`)) return;
    if (await removeThings({ what: 'change', path: p })) { if (S.whatifFile === p) S.whatifFile = null; renderWhatif(cfg); }
  }));
  if ($('#wdelall')) $('#wdelall').onclick = async () => {
    const ps = files.filter((f) => f.mine && !f.protected).map((f) => f.path);
    if (!confirm(`Move ${ps.length} change file(s) of this design to the trash?\n${ps.slice(0, 12).join('\n')}${ps.length > 12 ? '\n…' : ''}\n\nExamples the demo needs are kept; results stay (remove them in the list below). The trash can be restored.`)) return;
    if (await removeThings({ what: 'changes', paths: ps })) { S.whatifFile = null; renderWhatif(cfg); }
  };
  box.querySelectorAll('tr[data-path]').forEach((r) => (r.onclick = () => {
    S.whatifFile = r.dataset.path;
    box.querySelectorAll('tr[data-path]').forEach((x) => x.classList.toggle('pick', x === r));
    showChange(cfg, files.find((f) => f.path === r.dataset.path));
  }));
  const sel = files.find((f) => f.path === S.whatifFile);
  if (sel) showChange(cfg, sel);
  renderHistory(cfg, 'whatif');
}

function showChange(cfg, f) {
  if (!f) return;
  const docs = f.text.split(/^---[ \t]*$/m).filter((d) => d.split('\n').some((l) => l.trim() && !l.trim().startsWith('#')));
  const sims = docs.length > 0 && docs.every((d) => /^sim:\s*(true|yes|on)\b/im.test(d));
  $('#wisel').innerHTML = `<h3>Selected: ${esc(f.path)}</h3><pre class="yaml">${esc(f.text)}</pre>
    <div class="row"><button class="sec" id="wcheck">Check (no simulation)</button><button class="btn" id="wsim" ${sims ? '' : 'disabled'}
      title="${sims ? '' : 'the file has no sim: true'}">Simulate</button>
      <button class="mini" id="wcopy">copy into a new change file</button>
      ${f.protected ? '<span class="pill none" title="the demo needs this file">example: protected</span>' : '<button class="mini" id="wdel">delete file</button>'}
      <span class="muted">runs against <code>${esc(cfg)}</code>${sims ? '' : ' · to simulate, add <code>sim: true</code> to the file (copy it into a new one)'}</span></div>`;
  const go = async (check) => {
    try {
      const j = await api('/api/jobs', { kind: 'whatif', config: cfg, changes: f.path, check,
                                         label: `whatif ${check ? 'check' : 'sim'} ${f.file}` });
      watch(j.id, j); window.scrollTo(0, 0);
    } catch (e) { flash(e.message); }
  };
  $('#wcheck').onclick = () => go(true);
  $('#wsim').onclick = () => go(false);
  $('#wcopy').onclick = () => pasteChange(f.text, f.file.replace(/\.ya?ml$/, '') + '_v2');
  if ($('#wdel')) $('#wdel').onclick = async () => {
    if (!confirm(`Move ${f.path} to the trash? (its results stay; remove them in the list below)`)) return;
    if (await removeThings({ what: 'change', path: f.path })) { S.whatifFile = null; renderWhatif(cfg); }
  };
  $('#wisel').scrollIntoView({ block: 'nearest' });
}

function pasteChange(text, name) {
  const cfg = S.sel || S.lastSel;
  const box = $('#wipaste');
  if (!box) return;
  box.innerHTML = `<div class="card" style="background:#fbfcfe">
    <h3 style="margin-top:0">New YAML</h3>${kindSwitch('whatif')}
    <p class="muted">Paste a <b>what-if change file</b> (an LLM answer is fine: its \`\`\`yaml block is taken out).
      <b>Save and Check</b> writes <code>configs/whatif/gui/&lt;time&gt;_&lt;name&gt;.yaml</code> (logged in
      <code>cmd.log</code>) and runs the check against <code>${esc(cfg)}</code>; then press Simulate.</p>
    <div class="row"><label>name <input class="txt" id="pname" value="${esc(name || '')}" placeholder="filled from a # file: or # question: comment"></label></div>
    <textarea class="yaml" id="ptext" spellcheck="false" style="min-height:200px">${esc(text || '')}</textarea>
    <div class="row"><button class="btn" id="psave">Save and Check</button><button class="mini" id="pcancel">close</button>
      <span class="muted" id="pnote"></span></div><div id="pres"></div></div>`;
  bindSwitch('whatif');
  bindAutoName('whatif');
  $('#pcancel').onclick = () => { box.innerHTML = ''; };
  $('#psave').onclick = async () => {
    const note = unfence();
    let r;
    try { r = await api('/api/change/save', { name: $('#pname').value, text: $('#ptext').value }); }
    catch (e) { $('#pres').innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
    if (!r.ok) { $('#pres').innerHTML = `<div class="errbox">✘ ${esc(r.error)}</div>`; return; }
    S.whatifFile = r.path;
    if (note || (r.warnings || []).length) flash([note, ...(r.warnings || [])].filter(Boolean).join(' '));
    await renderWhatif(cfg);
    const j = await api('/api/jobs', { kind: 'whatif', config: cfg, changes: r.path, check: true,
                                       label: 'whatif check ' + r.path.split('/').pop() });
    watch(j.id, j); window.scrollTo(0, 0);
  };
  $('#ptext').focus();
}

// ------------------------------------------------------------------ LLM prompt tab (P2)
function renderPrompt(cfg) {
  const box = $('#tab-prompt');
  if (!cfg) return noCfg(box);
  const k = S.promptKind;
  box.innerHTML = card(`<h2>Prompt for an offline LLM · ${esc(cfg)}</h2>
    <p class="muted">Python builds the prompt (no LLM here): the rules and the relevant part of
      <code>docs/OFFLINE_LLM_GUIDE.md</code>, the facts of this run (stage list with real net names, an example file),
      the stages you clicked, and your request. Copy it into your LLM, then paste its answer back with the button below.</p>
    <div class="switch" id="pkind"><button data-k="whatif" class="${k === 'whatif' ? 'on' : ''}">What-if change file</button>
      <button data-k="config" class="${k === 'config' ? 'on' : ''}">Run config</button></div>
    <h3>Selected stages <span class="muted" style="font-weight:400">(click a net on the waterfall or a row in Explain)</span></h3>
    <div id="picks"></div>
    ${k === 'whatif' ? `<div class="row" style="margin-top:6px"><label><input type="checkbox" id="pnames" checked> include the names of the
      selected stages (reduced elements, layers)</label><label><input type="checkbox" id="ppoly" checked> and the polygon shape chain
      with node names</label></div>` : ''}
    <h3>Your request</h3>
    <textarea class="req" id="preq" placeholder="${isBlock(cfg) ? (k === 'whatif' ? 'e.g. what if flip-flop XFV had 10 % weaker transistors? or: stage 4 with 30 % less M2 resistance'
      : 'e.g. the same block with tol 0.1 and 0.3, start state credit 5c (your testbench stays as it is)')
      : k === 'whatif' ? 'e.g. what if the M4 on stage 3 had 30 % less resistance, polygon level?'
      : 'e.g. the same design, event A42 instead of A41, at 0.7 V and 25 C'}">${esc(S.promptReq)}</textarea>
    <div class="row"><button class="btn" id="pbuild">Build the prompt</button>
      <label title="copy the prompt to the clipboard as soon as it is built"><input type="checkbox" id="pautocopy" ${S.autoCopy === false ? '' : 'checked'}> and copy</label>
      <button class="sec" id="pcopy" disabled>Copy</button><button class="sec" id="panswer">Paste the LLM answer…</button>
      <span class="muted" id="pmsg"></span></div>
    <pre class="prompt hidden" id="ptxt"></pre>`);
  renderPicks();
  document.querySelectorAll('#pkind button').forEach((b) => (b.onclick = () => { S.promptKind = b.dataset.k; S.promptReq = $('#preq').value; renderPrompt(cfg); }));
  $('#preq').oninput = () => (S.promptReq = $('#preq').value);
  $('#pbuild').onclick = async () => {
    let r;
    $('#pmsg').textContent = S.picks.length ? 'reading the names of the selected stages…' : '';
    const names = $('#pnames') ? $('#pnames').checked : false, polygon = $('#ppoly') ? $('#ppoly').checked : false;
    try { r = await api('/api/prompt', { config: cfg, kind: S.promptKind, request: $('#preq').value, picks: S.picks, names, polygon }); }
    catch (e) { $('#pmsg').textContent = e.message; return; }
    $('#ptxt').textContent = r.text; $('#ptxt').classList.remove('hidden');
    $('#pcopy').disabled = false;
    $('#pmsg').textContent = `${r.text.split('\n').length} lines` + (r.guide ? '' : ' · docs/OFFLINE_LLM_GUIDE.md not found: rules missing');
    if ($('#pautocopy').checked) $('#pcopy').onclick(true);
  };
  $('#pautocopy').onchange = () => (S.autoCopy = $('#pautocopy').checked);    // kept while the page is open
  $('#pcopy').onclick = async (auto) => {
    const txt = $('#ptxt').textContent;
    const n = txt.split('\n').length;
    try { await navigator.clipboard.writeText(txt); $('#pmsg').textContent = `${n} lines · copied: paste it into your LLM`; }
    catch (e) {                                       // no clipboard permission: select it for Ctrl+C
      const r = document.createRange(); r.selectNodeContents($('#ptxt'));
      const s = getSelection(); s.removeAllRanges(); s.addRange(r); $('#pmsg').textContent = 'selected: press Ctrl+C';
    }
  };
  $('#panswer').onclick = () => {
    if (S.promptKind === 'config') { showTab('run'); renderPaste('', ''); }
    else { showTab('whatif').then(() => pasteChange('', '')); }
  };
}

function renderPicks() {
  const b = $('#picks');
  if (!b) return;
  b.innerHTML = S.picks.length ? S.picks.map((p, i) => `<span class="chip">${p.stage === null ? 'net' : 'stage ' + p.stage + ' ·'} ${esc(p.net)}
      <button data-i="${i}" title="remove">×</button></span>`).join('') : '<span class="muted">none</span>';
  b.querySelectorAll('button').forEach((x) => (x.onclick = () => {
    const p = S.picks[+x.dataset.i];
    togglePick(p.stage === null ? { input: true, net: p.net, stage: null } : p);
  }));
}

// ------------------------------------------------------------------ job result: snapshot, or a fix-prompt
async function jobResult(j) {
  const box = $('#jpage');
  if (!box) return;
  const argv = (j.cmd || '').split(/\s+/).slice(3);                // after "python3 -m pexreduce"
  const cfg = argv[1], ch = argv[argv.indexOf('--changes') + 1];
  if (j.state === 'failed' && !j.stopped) {
    const isChange = argv.includes('--changes');
    const file = isChange ? ch : cfg;                                  // the YAML the LLM should fix
    box.innerHTML = `<div class="errbox"><b>${isChange ? 'The tool refused the change file.' : 'The job failed.'}</b>
      <button class="sec" id="copyerr" title="short: for a chat that already has the rules">Copy for the LLM</button>
      ${isChange ? '<button class="ghost" id="fixp" title="with the rules and names: for a new chat">Build a full fix prompt</button>' : ''}
      <div class="muted" style="margin-top:4px">Copy = the command, the error and ${esc(file ? file.split('/').pop() : 'the file')}, to paste into the
        same LLM chat; then "Paste the LLM answer". ${isChange ? 'Full fix prompt = the same plus the rules, for a new chat.' : ''}</div></div>`;
    const errs = () => errorText(S.jobLines && S.jobLines.length ? S.jobLines : $('#jlog').textContent.split('\n'));
    const fileText = async () => { try { return file ? await (await fetch(fileUrl(file))).text() : ''; } catch (e) { return ''; } };
    $('#copyerr').onclick = async () => {
      const txt = ['pexreduce refused / failed on the file below.', '', 'Command:', '```', j.cmd, '```', '',
        'What the tool said:', '```', errs(), '```', '',
        `The file (${file}):`, '```yaml', (await fileText()).trimEnd(), '```', '',
        'Say the cause in one line, then answer with the whole corrected file in one ```yaml block (keep its `# file:` ' +
        'line). Change only what the error is about. If you need names you do not have, say which ' +
        '`explain --stage K [--mode polygon]` output you need instead of guessing.'].join('\n');
      try { await navigator.clipboard.writeText(txt); flash('copied: paste it into your LLM chat'); }
      catch (e) { $('#jlog').textContent = txt; flash('no clipboard access: the text is in the log box, select it and press Ctrl+C'); }
    };
    if ($('#fixp')) $('#fixp').onclick = async () => fixPrompt(cfg, 'whatif', await fileText(), errs());
    return;
  }
  if (!j.page) { box.innerHTML = ''; return; }
  let h = [];
  try { h = await api('/api/history?config=' + enc(cfg)); } catch (e) { /* link only */ }
  const x = h.find((e) => e.page === j.page);
  box.innerHTML = x ? `<div class="okbox">${snapshot(x)}</div>`
    : `<div class="okbox">Result page: <a href="${fileUrl(j.page)}" target="_blank">${esc(j.page.split('/').pop())}</a></div>`;
}

// what the LLM needs from a failed job: the tool's own message, or for a Python crash only the error and where it was
function errorText(lines) {
  const i = lines.findIndex((l) => l.startsWith('Traceback'));
  if (i < 0) return lines.slice(-12).join('\n');
  const before = lines.slice(Math.max(0, i - 4), i).filter((l) => l.trim());
  const tb = lines.slice(i + 1);
  const last = tb.filter((l) => l.trim() && !l.startsWith(' ')).pop() || '';
  const fr = tb.map((l, k) => [l, tb[k + 1] || '']).filter(([l]) => /^\s*File "/.test(l)).pop();
  const where = fr ? `${fr[0].trim().replace(/^File ".*\/(pexreduce\/[^"]+)"/, '$1')}: ${fr[1].trim()}` : '';
  return [...before, '', `The tool crashed on this file (it should have refused it with a clear message): ${last}`,
    where ? `  at ${where}` : '', 'Most likely one value in the file is not what the tool expects; compare each key with the rules above.']
    .filter((l) => l !== null).join('\n');
}

async function fixPrompt(cfg, kind, text, error) {
  S.promptKind = kind;
  S.lastSel = cfg || S.lastSel;
  await showTab('prompt');
  $('#pmsg').textContent = 'building the fix prompt…';
  let r;
  try { r = await api('/api/prompt', { config: cfg, kind, request: '', picks: [], names: false, polygon: false, fix: { text, error } }); }
  catch (e) { $('#pmsg').textContent = e.message; return; }
  $('#ptxt').textContent = r.text; $('#ptxt').classList.remove('hidden');
  $('#pcopy').disabled = false;
  $('#pmsg').textContent = `fix prompt: ${r.text.split('\n').length} lines; copy it, then "Paste the LLM answer…"`;
  if (S.autoCopy !== false && $('#pcopy')) {
    await $('#pcopy').onclick(true);
    $('#pmsg').textContent = `fix prompt: ${r.text.split('\n').length} lines · copied: paste it into your LLM, then "Paste the LLM answer…"`;
  }
}

// ------------------------------------------------------------------ jobs
function watch(id, info) {
  S.job = info || { id, state: 'queued' };
  S.since = 0;
  $('#jobcard').classList.remove('hidden');
  $('#jobcard').innerHTML = `<div class="row" style="margin:0"><h2 style="margin:0">Job ${id}</h2><span id="jstate" class="pill run">queued</span>
      <span class="muted" id="jtime"></span><button class="ghost" id="jstop">Stop</button></div>
    <div id="jprog" class="jprog hidden"><div class="pbar"><div class="pfill"></div></div><span class="ptext muted"></span></div>
    <pre class="cmd" id="jcmd"></pre><div id="jpage"></div><pre class="log" id="jlog"></pre>`;
  $('#jstop').onclick = async () => {
    if (!confirm('Stop this job? The run folder may be left half written.')) return;
    await api(`/api/jobs/${id}/stop`, {});
  };
  if (info) { $('#jcmd').textContent = info.cmd; $('#jstate').textContent = info.state; }
  clearInterval(S.timer);
  S.timer = setInterval(poll, 800);
  poll();
}

async function poll() {
  if (!S.job) return;
  let j;
  try { j = await api(`/api/jobs/${S.job.id}?since=${S.since}`); } catch (e) { return; }
  S.jobLines = (S.since ? (S.jobLines || []) : []).concat(j.lines || []);
  S.job = j;
  S.since = j.n;
  $('#jcmd').textContent = j.cmd;
  const log = $('#jlog');
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  if (j.lines.length) log.textContent += j.lines.join('\n') + '\n';
  if (atEnd) log.scrollTop = log.scrollHeight;
  const cls = { queued: 'run', running: 'run', done: 'ok', failed: 'bad', stopped: 'none' }[j.state];
  $('#jstate').className = 'pill ' + cls;
  $('#jstate').textContent = j.state + (j.rc !== null && j.rc !== undefined ? ` (exit ${j.rc})` : '');
  $('#jtime').textContent = j.elapsed ? `${j.elapsed} s` : '';
  const busy = j.state === 'queued' || j.state === 'running';
  progress(j, busy);
  $('#jobstate').textContent = busy ? `job ${j.id} ${j.state}: ${j.label} · ${j.elapsed} s` : 'no job running';
  $('#jobstate').classList.toggle('busy', busy);
  $('#jstop').style.display = busy ? '' : 'none';
  const rb = $('#runbtn'); if (rb) rb.disabled = busy;
  if (!busy && S.jobShown !== j.id + j.state) { S.jobShown = j.id + j.state; jobResult(j); }
  if (!busy) {
    clearInterval(S.timer);
    loadTrash();
    if (j.kind === 'run') S.stages = {};              // a new run: stage list may have changed
    await loadProject(true);
    const cfg = S.sel || S.lastSel;
    if (cfg && (S.tab === 'explain' || S.tab === 'whatif')) renderHistory(cfg, S.tab);
  }
  loadJobs();
}

// progress of a job, roughly: the time the same command took last time (kept in this browser), else milestones in
// its log (reading, reducing, simulating, report; what-if cases k of N). Never exact: reuse makes a run faster.
const PROG_KEY = 'pexreduce.jobtime';
const MILESTONES = [                                   // [regex on a log line, fraction done]
  [/^read /, 0.05], [/^\s*tol \S+\s+\{/, 0.2], [/^\s*polygon\s+\{/, 0.3], [/schematic: /, 0.35],
  [/source simulation: /, 0.25], [/^\s*path \d+ stages/, 0.35], [/^full DSPF: /, 0.75], [/worst .* (PASS|FAIL|INFO)/, 0.8],
  [/waveform charts/, 0.9], [/cut error/, 0.95], [/^\s*simulated \(/, 0.9], [/^report: /, 0.97], [/^page: /, 0.98], [/^summary: /, 0.99],
];
function progress(j, busy) {
  const box = $('#jprog');
  if (!box) return;
  let times = {};
  try { times = JSON.parse(localStorage.getItem(PROG_KEY) || '{}'); } catch (e) { times = {}; }
  if (!busy) {
    if (j.state === 'done' && j.elapsed > 1 && !S.progSaved?.[j.id]) {   // remember how long this command took
      times[j.cmd] = j.elapsed;
      const keys = Object.keys(times);
      if (keys.length > 200) delete times[keys[0]];
      try { localStorage.setItem(PROG_KEY, JSON.stringify(times)); } catch (e) { /* private mode */ }
      S.progSaved = { ...(S.progSaved || {}), [j.id]: 1 };
    }
    box.classList.add('hidden');
    return;
  }
  const lines = S.jobLines || [];
  let ph = 0;
  for (const ln of lines) for (const [re, f] of MILESTONES) if (f > ph && re.test(ln)) ph = f;
  const mc = lines.map((ln) => ln.match(/^multi-case what-if: (\d+) cases/)).find(Boolean);
  if (mc) {                                            // a sweep: cases done of N
    const n = +mc[1];
    const k = lines.filter((ln) => /^=== case \d+: /.test(ln)).length;
    ph = Math.max(ph, Math.min(0.97, (Math.max(0, k - 1) + 0.5) / n));
  }
  const last = times[j.cmd];
  const el = j.elapsed || 0;
  let pct, left = null, how;
  if (last) {
    pct = Math.max(ph * 0.9, Math.min(0.97, el / last));
    left = Math.max(0, last - el);
    how = `the last run of this command took ${Math.round(last)} s`;
  } else {                                             // creep toward the next milestone while the log is quiet
    const pp = S.progPh && S.progPh.id === j.id ? S.progPh : null;
    if (!pp || pp.ph !== ph) S.progPh = { id: j.id, ph, t: el };
    const quiet = el - S.progPh.t;
    pct = ph + (Math.min(0.97, ph + 0.25) - ph) * 0.8 * (1 - Math.exp(-quiet / 20));
    if (pct >= 0.1) left = el * (1 - pct) / pct;
    how = 'from the log (no earlier run of this command in this browser)';
  }
  S.progMax = S.progMax && S.progMax.id === j.id ? S.progMax : { id: j.id, v: 0 };
  pct = S.progMax.v = Math.max(S.progMax.v, pct);      // never backwards (a milestone below the time estimate)
  box.classList.remove('hidden');
  box.querySelector('.pfill').style.width = `${Math.round(100 * Math.max(0.02, pct))}%`;
  box.querySelector('.ptext').textContent = j.state === 'queued' ? 'queued'
    : `≈ ${Math.round(100 * pct)} %${left !== null ? ` · about ${left < 90 ? Math.round(left) + ' s' : Math.round(left / 60) + ' min'} left` : ''} · ${how}`;
}

async function loadJobs() {
  const js = await api('/api/jobs');
  $('#jobs').innerHTML = js.length ? js.map((j) => `<div class="job" data-id="${j.id}"><b>#${j.id}</b> ${esc(j.label)}
      <span class="pill ${{ queued: 'run', running: 'run', done: 'ok', failed: 'bad', stopped: 'none' }[j.state]}">${j.state}</span>
      <span class="muted">${esc(j.started)}</span></div>`).join('') : '<div class="muted pad">none yet</div>';
  document.querySelectorAll('.job').forEach((d) => (d.onclick = () => watch(+d.dataset.id)));
  return js;
}

// first paint from the data embedded in the page (no fetch); later refreshes use the API
(function start() {
  const init = window.PEX_INIT;
  $('#newcfg').onclick = () => { showTab('run'); renderPaste('', ''); };
  document.querySelectorAll('.tab').forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
  loadTrash();
  const tab = (location.hash.match(/tab=(\w+)/) || [])[1];
  const hq = (location.hash.match(/[&#]q=([^&]+)/) || [])[1];         // Name lookup: #...&tab=names&q=NAME
  if (hq) S.namesQ = decodeURIComponent(hq);
  const want = decodeURIComponent((location.hash.match(/cfg=([^&]+)/) || [])[1] || '');
  loadProject(false, init);
  window.addEventListener('hashchange', () => {      // a #cfg=... link in the page (internal: its source config)
    const w = decodeURIComponent((location.hash.match(/cfg=([^&]+)/) || [])[1] || '');
    if (w && w !== S.sel && (S.configs || []).some((x) => x.path === w)) select(w);
  });
  const c = init.configs.find((x) => x.path === want) || init.configs[0];
  if (c) select(c.path, true, c);
  if (tab && tab !== 'run' && $('#tab-' + tab)) showTab(tab);
  loadJobs().then((js) => {                        // a job started earlier (other tab, before a reload): follow it
    const live = js.find((j) => j.state === 'running' || j.state === 'queued');
    if (live) watch(live.id, live);
  });
})();

// ------------------------------------------------------------------ Name lookup: one name on every level + where it is drawn
function rcTable(n) {                                  // Name lookup: RC of one net on every level
  const lv = Object.entries(n.rc || {}).filter(([, v]) => v);
  if (!lv.length) return '';
  return `<table style="font-size:12px"><tr><th>level</th><th class="n">R (count)</th><th class="n">R total (ohm)</th><th class="n">Cg (fF)</th><th class="n">Cc (fF)</th></tr>`
    + lv.map(([k, v]) => (v.skipped ? `<tr><td>${esc(k)}</td><td colspan="4" class="muted">${esc(v.skipped)}</td></tr>`
      : `<tr><td>${esc(k)}</td><td class="n">${v.R}</td><td class="n">${v.Rsum}</td><td class="n">${v.C}</td><td class="n">${v.Cc}</td></tr>`)).join('')
    + `</table>${n.rmax !== undefined ? `<span class="muted">reduced: driver → farthest receiver ${n.rmax} ohm</span>` : ''}`;
}
async function renderNames(cfg, q, pick) {
  const box = $('#tab-names');
  if (!cfg) return noCfg(box);
  q = q ?? S.namesQ ?? ''; pick = pick ?? S.namesPick ?? '';
  S.namesQ = q; S.namesPick = pick;
  const [ev, tol] = pick ? pick.split('|') : ['', ''];
  if (!box.querySelector('#nq') || box.dataset.cfg !== cfg) {
    box.dataset.cfg = cfg;
    box.innerHTML = card(`<h2>Name lookup · ${esc(cfg)}</h2>
      <p class="muted">Type a net, device, pin, node, instance, instance pin (<code>XN0P.A</code>), cell type or reduced element name
        (any part; <code>*</code> <code>?</code> wildcards; several words must all match). The tables give its
        stage and its name in every netlist of the run: DSPF, polygon, reduced (the tol picked), pi (the simplest level)
        and the CDL; the names explain, what-if and <code>monitor:</code> take. Click a row to find it in the schematic below.</p>
      <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px">
        <input id="nq" type="text" list="nqlist" autocomplete="off" placeholder="e.g. CLK · XFF0/PD1 · MXFF0/MM5 · XN0P.A · NAND3* · R_CD_XFC" style="flex:1"><datalist id="nqlist"></datalist>
        <select id="nt" title="event / reduced level"></select><button id="ngo">Look up</button></div>
      <div id="nres"></div>`) + `<div id="nsch"></div>`;
    $('#nq').value = q;
  }
  const go = () => renderNames(cfg, $('#nq').value, $('#nt').value);
  $('#ngo').onclick = go;
  $('#nq').onkeydown = (e) => { if (e.key === 'Enter') go(); };
  $('#nq').oninput = () => {                             // autocomplete: names starting with what is typed
    clearTimeout(S.nqT);
    const v = $('#nq').value.trim();
    if (v.length < 2 || /\s/.test(v)) return;
    S.nqT = setTimeout(async () => {
      try {
        const got = await api(`/api/names/complete?config=${enc(cfg)}&q=${enc(v)}&event=${enc(ev)}&tol=${enc(tol)}`);
        $('#nqlist').innerHTML = (got || []).map((x) => `<option value="${esc(x)}">`).join('');
      } catch (e) { /* no run yet */ }
    }, 200);
  };
  let r;
  try { r = await api(`/api/names?config=${enc(cfg)}&q=${enc(q)}&event=${enc(ev)}&tol=${enc(tol)}`); }
  catch (e) { $('#nres').innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  if (S.tab !== 'names' || (S.sel || S.lastSel) !== cfg) return;
  const key = (c) => c.event + '|' + c.tol;
  $('#nt').innerHTML = (r.choices || []).map((c) => `<option value="${esc(key(c))}"${key(c) === key(r) ? ' selected' : ''}>${esc((c.event ? c.event + ' · ' : '') + 'tol ' + c.tol)}</option>`).join('');
  $('#nt').onchange = go;
  if (r.error || r.hint) { $('#nres').innerHTML = `<p class="muted">${esc(r.error || r.hint)}</p>`; $('#nsch').innerHTML = ''; return; }
  const list = (a, n = 4) => (a && a.length ? esc(a.slice(0, n).join(', ')) + (a.length > n ? ` <span class="muted">+${a.length - n}</span>` : '') : '<span class="muted">—</span>');
  const cell = (v) => (v === '' || v === undefined || v === null ? '<span class="muted">—</span>' : esc(v));
  const iq = (x) => `<a href="#" class="nq" data-q="${esc(x)}">${esc(x)}</a>`;     // click: look this name up
  const conn = (c) => (!c || (!c.drivers.length && !c.receivers.length) ? '<span class="muted">—</span>'
    : `${c.drivers.length ? 'from ' + c.drivers.map(iq).join(', ') : ''}${c.drivers.length && c.receivers.length ? '<br>' : ''}${c.receivers.length ? 'to ' + c.receivers.slice(0, 8).map(iq).join(', ') + (c.receivers.length > 8 ? ` <span class="muted">+${c.receivers.length - 8}</span>` : '') : ''}`);
  const acts = (kind, i) => `<button class="mini" data-act="menu" data-kind="${kind}" data-i="${i}" title="explain / what-if / LLM prompt / monitor / copy">⋯</button>`;
  const nrows = r.nets.map((n, i) => `<tr class="click" data-k="net" data-i="${i}"><td>${cell(n.stage)}</td><td><b>${esc(n.net)}</b></td>
      <td>${list(n.dspf, 2)}${n.pins ? ` <span class="muted">(${n.pins} pins)</span>` : ''}</td><td>${n.poly_same ? '<span class="muted">= DSPF</span>' : list(n.polygon, 2)}</td><td>${list(n.reduced, 3)}</td>
      <td>${list(n.pi, 3)}</td><td>${cell(n.cdl)}</td><td>${acts('net', i)}</td></tr>`
      + `<tr class="rcrow"><td></td><td colspan="7"><div style="display:flex;gap:24px;align-items:flex-start;font-size:12px">
          <div><span class="muted">connected:</span> ${conn(n.conn)}</div>${n.rc ? `<div>${rcTable(n)}</div>` : ''}</div></td></tr>`).join('');
  const prows = r.pins.map((p, i) => `<tr class="click" data-k="pin" data-i="${i}"><td>${cell(p.stage)}</td><td><b>${esc(p.device)}</b></td><td>${esc(p.pin)}</td>
      <td>${iq(p.net)}</td><td>${cell(p.dspf)}</td><td>${p.polygon === '= DSPF' ? '<span class="muted">= DSPF</span>' : cell(p.polygon)}</td><td>${cell(p.reduced)}</td><td>${cell(p.pi)}</td><td>${cell(p.cdl)}</td><td>${acts('pin', i)}</td></tr>`).join('');
  const tl = esc('tol ' + r.tol);
  const ipins = (r.inst_pins || []).map((x, i) => `<tr class="click" data-k="ipin" data-i="${i}"><td><b>${iq(x.instance)}</b>.${esc(x.pin)}</td><td>${esc(x.cell)}</td><td>${esc(x.cdl_net)}</td>
      <td>${iq(x.dspf_net)}</td><td>${(x.mos || []).map(esc).join(', ') || '<span class="muted">—</span>'}</td></tr>`).join('');
  const insts = (r.instances || []).slice(0, 60).map((x, i) => `<tr class="click" data-k="inst" data-i="${i}"><td><b>${iq(x.instance)}</b></td><td>${esc(x.cell)}</td>
      <td style="font-size:12px">${x.pins.map((pp) => `${esc(pp.pin)}=${esc(pp.net)}`).join(' ')}</td></tr>`).join('');
  const el = r.element;
  $('#nres').innerHTML = (r.used ? `<p class="muted">found as <b>${esc(r.used)}</b> (another spelling of ${esc(q)})</p>` : '')
    + (r.cells && r.cells.length ? `<p>${r.cells.map((c) => `cell <b>${esc(c.cell)}</b>: ${c.count} instance${c.count === 1 ? '' : 's'}`).join(' · ')}</p>` : '')
    + (ipins ? `<h3>Instance pins</h3><table class="wide"><tr><th>instance.pin</th><th>cell</th><th>CDL net</th><th>DSPF net</th><th>transistor pins on it (inside the instance)</th></tr>${ipins}</table>` : '')
    + (insts ? `<h3>Instances (${r.instances.length})</h3><table class="wide"><tr><th>instance</th><th>cell</th><th>pins = CDL nets</th></tr>${insts}</table>` : '')
    + (el ? (el.error ? `<p class="muted">${esc(el.name)}: ${esc(el.error)}</p>` : `<h3>Element ${esc(el.name)} (reduced ${tl})</h3><p>made of ${el.count} DSPF ${esc(el.kind)} element${el.count === 1 ? '' : 's'}:
        <span style="font-size:12px">${el.parts.map((x) => `${esc(x[0])} <span class="muted">${Number(x[1]).toPrecision(4)}</span>`).join(', ')}${el.more ? ' …' : ''}</span></p>`) : '')
    + (nrows ? `<h3>Nets (${r.nets.length})</h3><table class="wide"><tr><th>stage</th><th>net (DSPF)</th><th>DSPF pin nodes</th>
      <th>polygon nodes</th><th>reduced nodes (${tl})</th><th>pi nodes</th><th>CDL net</th><th></th></tr>${nrows}</table>` : '')
    + (prows ? `<h3>Device pins (${r.pins.length})</h3><table class="wide"><tr><th>stage</th><th>device</th><th>pin</th><th>net</th><th>DSPF node</th>
      <th>polygon node</th><th>reduced node (${tl})</th><th>pi node</th><th>CDL device pin = net</th><th></th></tr>${prows}</table>` : '')
    + (r.monitor ? '<h3>Waveform (monitor:)</h3><div id="nmon" class="muted">loading…</div>' : '')
    + (!nrows && !prows && !ipins && !insts && !el ? `<p class="muted">no match${r.why ? ': ' + esc(r.why) : ''}</p>`
      + (r.suggest && r.suggest.length ? `<p>did you mean: ${r.suggest.map(iq).join(' · ')}</p>` : '') : '')
    + (r.more ? '<p class="muted">more matches not shown: narrow the search</p>' : '');
  $('#nres').querySelectorAll('a.nq').forEach((a) => (a.onclick = (e) => { e.preventDefault(); e.stopPropagation(); $('#nq').value = a.dataset.q; go(); }));
  const names = (kind, i) => {
    const it = kind === 'net' ? r.nets[i] : r.pins[i];
    return kind === 'net' ? { name: it.net, all: [`DSPF ${it.net}`, `reduced ${(it.reduced || []).join(' ')}`, `pi ${(it.pi || []).join(' ')}`, `CDL ${it.cdl || ''}`] }
      : { name: `${it.device}:${it.pin}`, all: [`DSPF ${it.dspf}`, `polygon ${it.polygon}`, `reduced ${it.reduced}`, `pi ${it.pi || ''}`, `CDL ${it.cdl || ''}`] };
  };
  const clip = (t, msg) => { try { navigator.clipboard.writeText(t).then(() => flash(msg), () => flash(t)); } catch (e) { flash(t); } };
  $('#nres').querySelectorAll('button[data-act]').forEach((b) => (b.onclick = (e) => {
    e.stopPropagation();
    const kind = b.dataset.kind, i = +b.dataset.i, nm = names(kind, i);
    const it = kind === 'net' ? r.nets[i] : r.pins[i];
    const st = it.stage !== '' && it.stage !== undefined ? { stage: +it.stage, net: it.net } : { input: true, net: it.net, stage: null };
    stageMenu(e, cfg, st);
    const m = $('#popmenu');                              // Name lookup: two more items
    m.insertAdjacentHTML('beforeend', `<div class="i" data-x="mon">Copy a <code>monitor:</code> line for ${esc(nm.name)}</div>
      <div class="i" data-x="copy">Copy its names on every level</div>`);
    m.querySelectorAll('.i[data-x]').forEach((d) => (d.onclick = () => {
      hideMenu();
      if (d.dataset.x === 'mon') clip(`monitor: [${/[:\s]/.test(nm.name) ? '"' + nm.name + '"' : nm.name}]`, 'monitor: line copied: paste it into the run yaml');
      else clip(nm.all.join('\n'), 'names copied');
    }));
  }));
  if (r.monitor) {
    try {
      const d = await (await fetch(fileUrl(r.monitor.file))).json();
      const e = d.names.find((x) => x.name === r.monitor.name);
      const col = {}; d.levels.forEach((l, k) => { col[l.key] = MON_COLORS[k % MON_COLORS.length]; });
      const on = new Set([d.reference]);
      const drawM = () => {
        $('#nmon').innerHTML = d.levels.filter((l) => e.waves[l.key]).map((l) => `<span class="lvchip${on.has(l.key) ? ' on' : ''}" data-l="${esc(l.key)}" style="--c:${col[l.key]}">${esc(l.label)}</span>`).join('')
          + monChart(e, d.levels, on, col);
        $('#nmon').querySelectorAll('.lvchip').forEach((c) => (c.onclick = () => { if (on.has(c.dataset.l)) on.delete(c.dataset.l); else on.add(c.dataset.l); drawM(); }));
      };
      drawM();
    } catch (err) { $('#nmon').textContent = err.message; }
  }
  const sc = r.schematics || {};
  if (!S.namesView || !sc[S.namesView]) S.namesView = sc.reduced ? 'reduced' : 'cdl';
  const show = async (k, i) => {
    const k0 = k;
    const it = k === 'net' ? r.nets[i] : k === 'pin' ? r.pins[i] : k === 'ipin' ? r.inst_pins[i] : r.instances[i];
    if (k === 'ipin' || k === 'inst') {                 // an instance: its box (CDL page by default)
      if (!S.namesView || S.namesView === 'reduced') S.namesView = sc.cdl ? 'cdl' : 'reduced';
      it.net = it.instance; it.reduced = [];
      k = 'net';
    }
    $('#nres').querySelectorAll('tr.pick').forEach((x) => x.classList.remove('pick'));
    const tr = $('#nres').querySelector(`tr[data-k="${k0}"][data-i="${i}"]`);
    if (tr) tr.classList.add('pick');
    S.namesLast = [k0, i];
    const views = ['reduced', 'cdl'].filter((v) => sc[v]);
    const sb = $('#nsch');
    if (!views.length) { sb.innerHTML = card('<p class="muted">no schematic in this run (emit.schematic)</p>'); return; }
    sb.innerHTML = card(`<div style="display:flex;gap:8px;align-items:center"><h3 style="margin:0">Schematic</h3>
        ${views.map((v) => `<button class="mini${v === S.namesView ? ' on' : ''}" data-v="${v}">${v === 'reduced' ? 'reduced (' + tl + ')' : 'CDL (pre-layout)'}</button>`).join('')}
        <span class="muted" id="nhow">finding ${esc(k === 'net' ? it.net : it.device)}…</span></div><div class="wf sch" id="nsvg"></div>`);
    sb.querySelectorAll('button[data-v]').forEach((b) => (b.onclick = () => { S.namesView = b.dataset.v; show(k0, i); }));
    let L;
    try {
      L = await api(`/api/locate?config=${enc(cfg)}&event=${enc(r.event)}&tol=${enc(r.tol)}&view=${S.namesView}&kind=${k}` +
        `&name=${enc(k === 'net' ? it.net : it.device)}&nodes=${enc((k === 'net' ? it.reduced : [it.reduced]).join(','))}`);
    } catch (e) { $('#nhow').textContent = e.message; return; }
    if (L.error) { $('#nhow').textContent = L.error; return; }
    let svg;
    try { svg = await (await fetch(fileUrl(L.svg))).text(); } catch (e) { $('#nhow').textContent = e.message; return; }
    const b = $('#nsvg');
    if (!b) return;
    b.innerHTML = safeSvg(svg);
    $('#nhow').innerHTML = `${esc(L.how)} · <a href="${fileUrl(L.svg)}" target="_blank">${esc(L.svg.split('/').slice(-1)[0])}</a>`;
    zoomable(b);
    const t = b.querySelectorAll('svg text')[L.index];
    if (!t) return;
    t.classList.add('hl');
    try {
      const bb = t.getBBox();
      const NS = 'http://www.w3.org/2000/svg';
      const rc = document.createElementNS(NS, 'rect');
      for (const [a, v] of [['x', bb.x - 4], ['y', bb.y - 3], ['width', bb.width + 8], ['height', bb.height + 6], ['rx', 3],
        ['fill', '#fff1a8'], ['stroke', '#ec4647'], ['stroke-width', 2]]) rc.setAttribute(a, v);
      t.parentNode.insertBefore(rc, t);
    } catch (e) { /* not rendered yet */ }
    if (b.zoomTo) b.zoomTo(1.6, t);
  };
  $('#nres').querySelectorAll('tr[data-k]').forEach((tr) => (tr.onclick = () => show(tr.dataset.k, +tr.dataset.i)));
  if (r.nets.length) show('net', 0); else if (r.pins.length) show('pin', 0);
  else if ((r.inst_pins || []).length) show('ipin', 0); else if ((r.instances || []).length) show('inst', 0); else $('#nsch').innerHTML = '';
}
