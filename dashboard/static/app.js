'use strict';

const $ = id => document.getElementById(id);
const el = (tag, cls, value) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value != null) node.textContent = String(value);
  return node;
};
const put = (node, value) => { if (node.textContent !== value) node.textContent = value; };
const clockTime = iso => iso ? iso.slice(11, 16) : '—';
const num = value => new Intl.NumberFormat('en-AU', {maximumFractionDigits: 1}).format(value);
function compact(value = 0) {
  if (value >= 1e6) return num(value / 1e6) + ' M';
  if (value >= 1000) return num(value / 1000) + ' k';
  return num(value);
}
function duration(value) {
  if (value == null) return '—';
  const s = Math.max(0, Math.floor(value));
  return s >= 3600 ? Math.floor(s / 3600) + ' h ' + Math.floor(s % 3600 / 60) + ' min'
    : s >= 60 ? Math.floor(s / 60) + ' min ' + s % 60 + ' s' : s + ' s';
}
function ago(seconds) {
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' min ago';
  if (seconds < 86400) return Math.floor(seconds / 3600) + ' h ago';
  return Math.floor(seconds / 86400) + ' d ago';
}
function resetCountdown(stamp,now) {
  const seconds=Math.ceil(Date.parse(stamp)/1000-now);
  if (seconds<=0) return 'Reset time passed';
  const days=Math.floor(seconds/86400);
  const clock=[Math.floor(seconds/3600)%24,Math.floor(seconds/60)%60,seconds%60]
    .map(n=>String(n).padStart(2,'0')).join(':');
  return 'Resets in '+(days ? days+'d ' : '')+clock;
}
const totalTokens = r => (r.tokens.input_tokens || 0) + (r.tokens.output_tokens || 0);
const modelName = r => r.model || 'Model unavailable';
const glyphs = {command_execution: '›', file_change: '✎', web_search: '⌕', agent_message: '¶', error: '!'};
const checksResult = c => c.exit === null ? 'Timed out' : c.exit === 0 ? 'Passed' : 'Failed';
function glyph(s) {
  let colour = 'cyan';
  if (s.type === 'error' || (s.type === 'command_execution' && s.exit_code != null && s.exit_code !== 0)) colour = 'bad';
  else if (s.type === 'command_execution' && s.exit_code === 0) colour = 'good';
  return el('span', 'glyph ' + colour, glyphs[s.type] || '·');
}
function status(r) {
  const label = {ok: 'OK', failed: 'Failed', running: 'Running', starting: 'Starting', stopped: 'Stopped'}[r.status];
  const node = el('span', 'status ' + r.status);
  node.append(el('i'), document.createTextNode(label));
  return node;
}
const rendered = new WeakMap();
function changed(node, key, render) {
  const signature = JSON.stringify(key);
  if (rendered.get(node) === signature) return;
  render();
  rendered.set(node, signature);
}
let state, selected, pinned = false, filter = 'All', observed = 0, detailKey, request;
let currentHero;
const cards = new Map();
let motionEnabled = true, wholeDay = false, snapshotSeconds = 0;
try { motionEnabled = localStorage.getItem('channel-motion') !== 'off'; } catch {}
const motionButton = $('motion');
function setMotion() {
  motionButton.setAttribute('aria-pressed',String(motionEnabled));
  document.documentElement.classList.toggle('motion-off',!motionEnabled);
}
setMotion();
motionButton.onclick = () => {
  motionEnabled = !motionEnabled;
  try { localStorage.setItem('channel-motion',motionEnabled ? 'on' : 'off'); } catch {}
  setMotion();
  if (!motionEnabled) for (const animation of document.getAnimations()) animation.cancel();
  document.dispatchEvent(new Event('motionchange'));
};
$('whole-day').onclick = () => {
  wholeDay = !wholeDay;
  $('whole-day').setAttribute('aria-pressed',String(wholeDay));
  if (state) timeline();
};
let circulatingTokens = 0, circulationLoad = 0, thinking = false;
let axisMinute = null;
const liveRates = new Map();
function updateSignals(now,delta) {
  circulatingTokens=0;
  let weighted=0;
  for (const [stamp,amount] of state.activity.token_samples) {
    const remaining=1-(now-stamp)/3600;
    if (remaining<=0) continue;
    circulatingTokens+=amount; weighted+=amount*Math.min(1,remaining);
  }
  circulationLoad=weighted/(weighted+50000);
  thinking=false;
  for (const r of liveRates.values()) {
    const wait=r.current_wait;
    if (!r.event_bytes_per_second && !(wait && wait.remaining>delta*wait.rate)) thinking=true;
  }
  $('growth').title='Circulation · '+num(circulatingTokens)+' tokens recorded in the last hour. Recent tokens carry more weight.';
}

function header() {
  const {selftest: test, allowance, totals} = state;
  const mode = $('mode-chip');
  mode.classList.toggle('active', Boolean(state.live.length));
  put(mode.lastElementChild, state.mode.toUpperCase());
  const age = test.age_hours, old = age != null && age > 168;
  const word = test.ok == null ? 'unknown' : test.ok ? 'passed' : 'failed';
  const ageText = age == null ? '' : ' ' + ago(age * 3600);
  changed($('selftest'), [word, ageText, old], () => {
    const node = $('selftest');
    node.classList.toggle('bad', test.ok === false || old);
    node.replaceChildren(el('span', 'shield', test.ok && !old ? '✓' : '!'), 'Sandbox ', el('b', '', word + ageText));
    node.title = old ? 'Sandbox self-test older than seven days' : 'Last sandbox self-test';
  });
  changed($('allowance'), allowance, () => {
    const ring = el('i', 'ring');
    ring.style.setProperty('--fill', Math.min(100, allowance?.percent || 0) + '%');
    $('allowance').replaceChildren(ring, 'Allowance ', el('b', '', allowance ? num(allowance.percent) + '%' : '—'));
    $('allowance').title = allowance ? allowance.window + ' used, resets ' + allowance.resets : 'No allowance recorded';
  });
  if (!$('runs-stat').firstChild) {
    $('runs-stat').append('Runs today ',el('b')); $('tokens-stat').append('Tokens ',el('b'),el('span','header-mix'));
  }
  roll($('runs-stat').lastChild,totals.runs,num);
  roll($('tokens-stat').children[0],totals.tokens_in+totals.tokens_out);
  changed($('tokens-stat').lastChild,[totals.tokens_in,totals.tokens_out],()=>
    $('tokens-stat').lastChild.replaceChildren(tokenSplit(totals.tokens_in,totals.tokens_out)));
}

function beads(container, items, blank) {
  changed(container, [items, blank], () => {
    const previous = new Set([...container.children].map(node=>node.dataset.step));
    container.replaceChildren();
    if (!items.length) container.append(el('span', 'muted', blank));
    for (const s of items) {
      const bead = el('div', 'bead');
      bead.append(s.check ? el('span', s.exit === 0 ? 'glyph good' : 'glyph bad', s.exit === 0 ? '✓' : '!') : glyph(s),
        el('span', 'single-line', s.label));
      if (s.type === 'command_execution') bead.append(el('small','exit-label', s.exit_code == null ? 'Pending' : 'Exit ' + s.exit_code));
      bead.title = s.label;
      bead.dataset.step = JSON.stringify([s.id,s.label]);
      container.append(bead);
      if (!previous.has(bead.dataset.step)) enter(bead);
    }
  });
}
function hero() {
  const r = currentHero;
  if (!r) {
    put($('transmission'), 'No handoffs'); put($('hero-status'), 'Idle · waiting for the first brief');
    put($('claude-info'), 'Session unavailable'); put($('codex-info'), 'Model unavailable');
    $('channel').classList.remove('working', 'astra-node');
    beads($('hero-checks'), [], ''); beads($('hero-steps'), [], ''); timers(); return;
  }
  const working = r.status === 'running';
  $('channel').classList.toggle('working', working);
  $('channel').classList.toggle('astra-node', modelName(r).includes('astra'));
  put($('transmission'), r.tag);
  put($('claude-info'), [r.claude_session || 'Session unavailable', r.claude_effort].filter(Boolean).join(' · '));
  put($('codex-info'), [shortModel(modelName(r)), r.effort].filter(Boolean).join(' · '));
  beads($('hero-steps'), state.hero_steps, working ? 'Awaiting the first step' : 'No steps recorded');
  beads($('hero-checks'), state.hero_checks.map(c => ({check: true, exit: c.exit, label: checksResult(c) + ' · ' + c.command})),
    working ? 'Awaiting report' : 'No checks recorded');
  timers();
}
function timers() {
  if (!state || document.hidden) return;
  const r = currentHero;
  const delta = Math.max(0, (performance.now() - observed) / 1000);
  const now = snapshotSeconds + delta;
  updateSignals(now,delta);
  const {last_brief_at:brief,last_claude_at:claude,last_codex_at:codex} = state.activity;
  put($('brief-age'),brief==null ? '' : 'Last brief '+ago(now-brief));
  put($('codex-state'),thinking ? 'Thinking' : codex==null ? '' : 'Last step '+ago(now-codex));
  $('claude-info').parentNode.title=claude==null ? 'Resting · no recorded Claude action' : 'Breathing · last brief, resume or check '+ago(now-claude);
  $('codex-info').parentNode.title=(r ? modelName(r)+' · ' : '')+
    (codex==null ? 'Resting · no recorded step' : 'Breathing · last Codex step '+ago(now-codex))+
    (thinking ? '. Thinking · a live event log is quiet.' : '');
  const reset=$('plan-reset');
  if (reset?.dataset.at) {
    reset.title=reset.dataset.label;
    put(reset,resetCountdown(reset.dataset.at,now));
  }
  if (state.allowance?.reset_at) $('allowance').title=state.allowance.window+' used · resets '+state.allowance.resets+
    ' · '+resetCountdown(state.allowance.reset_at,now);
  const secs = Math.floor((r?.seconds || 0) + (r && state.live.includes(r.name) ? delta : 0));
  const pad = n => String(n).padStart(2, '0');
  put($('elapsed'), (secs >= 3600 ? pad(Math.floor(secs / 3600)) + ':' : '') + pad(Math.floor(secs / 60) % 60) + ':' + pad(secs % 60));
  for (const row of liveRates.values()) {
    const metrics=cards.get(row.name)?.querySelector('.row-metrics');
    const elapsed=row.seconds+delta;
    if (metrics) put(metrics,duration(elapsed)+' · '+row.waits+(row.waits===1?' wait':' waits'));
    if (selected===row.name && $('detail-header').dataset.name===row.name) {
      const tile=$('detail-header').querySelector('.stat-tile strong');
      if (tile) put(tile,duration(elapsed));
    }
  }
  const wait = state.active_wait, left = wait ? Math.ceil(wait.remaining - delta * wait.rate) : 0;
  $('wait-band').hidden = left <= 0;
  if (left > 0) {
    put($('wait-band'), 'OpenAI asked Codex to wait ' + num(wait.seconds) + ' s · ' + left + ' s left');
    $('wait-band').style.setProperty('--remaining', Math.min(100, left / wait.seconds * 100) + '%');
    put($('hero-status'), 'Waiting · OpenAI rate limit');
  } else if (r?.status === 'starting') put($('hero-status'), 'Starting · awaiting the brief');
  else if (r?.status === 'running') put($('hero-status'), 'Running · Codex has the brief');
  else if (r) {
    const since = (Date.parse(state.now) - Date.parse(r.ended || r.started)) / 1000 + delta;
    put($('hero-status'), 'Idle · last run ' + ago(Math.max(0, since)) + ' · ' + r.status);
  }
  const minute=Math.floor(now/60);
  if (state.live.length && minute!==axisMinute) {
    axisMinute=minute; timeline();
  }
}

function axisFit(rows,whole) {
  if (whole || !rows.length) return [0,86400];
  const starts=rows.map(r=>secondsOfDay(r.started));
  const ends=rows.map((r,i)=>r.ended ? (r.ended.slice(0,10)===r.started.slice(0,10) ? secondsOfDay(r.ended) : 86400)
    : starts[i]+Math.max(0,r.seconds));
  return [Math.max(0,Math.min(...starts)-1200),Math.min(86400,Math.max(...starts,...ends)+1200)];
}
function timeline() {
  const elapsed=Math.max(0,(performance.now()-observed)/1000);
  const today = state.runs.filter(r => r.started.startsWith(state.day))
    .map(r=>r.status==='running' || r.status==='starting' ? {...r,seconds:r.seconds+elapsed} : r);
  const checks = state.checks.filter(c => c.when?.startsWith(state.day));
  put($('day'), new Date(state.day + 'T12:00:00').toLocaleDateString('en-AU', {weekday:'short',day:'numeric',month:'short',year:'numeric'}));
  const key = [state.day,wholeDay,today.map(r => [r.name, r.revision, r.started, r.status, Math.floor(r.seconds / 60)]), checks];
  changed($('timeline'), key, () => {
    const [lo,hi]=axisFit(today,wholeDay), width=Math.max(860,$('timeline').clientWidth-52);
    const scale=t=>width*(t-lo)/(hi-lo), x=t=>scale(secondsOfDay(t));
    const ends=[], roots=[];
    for (const r of [...today].reverse()) {
      const start=x(r.started), span=Math.max(0,r.ended ? (Date.parse(r.ended)-Date.parse(r.started))/1000 : r.seconds);
      const end=r.ended ? (r.ended.slice(0,10)===state.day ? x(r.ended) : width) : Math.min(width,start+span*width/(hi-lo));
      let lane=ends.findIndex(last=>last<start-5); if (lane<0) lane=ends.length;
      ends[lane]=Math.max(start+3,end); roots.push({r,start,end:ends[lane],span,lane});
    }
    const base=Math.max(38,ends.length*17+12), map=svg('svg',{viewBox:'0 0 '+width+' '+(base+33),class:'root-map',role:'group','aria-label':'Daily root map'});
    const tick=[300,600,900,1800,3600,7200,14400].find(step=>(hi-lo)/step<=8);
    for (let t=Math.ceil(lo/tick)*tick;t<=hi;t+=tick) {
      const px=scale(t);line(map,px,0,px,base+12,'#ffffff16');
      const time=String(Math.floor(t/3600)).padStart(2,'0')+':'+String(Math.floor(t/60)%60).padStart(2,'0');
      label(map,px,base+30,time,px>width-22?'end':px<22?'start':'middle');
    }
    const parents=new Map(roots.map(root=>[root.r.name,root]));
    for (const {r,start,lane} of roots) {
      const parent=parents.get(r.resumed_from);
      if (!parent) continue;
      const y=12+parent.lane*17, next=12+lane*17, mid=(start+parent.end)/2;
      map.append(svg('path',{d:'M'+parent.end+' '+y+' C'+mid+' '+(y+8)+' '+mid+' '+(next-8)+' '+start+' '+next,
        stroke:hue(r.model),'stroke-opacity':.42,'stroke-dasharray':'2 3',fill:'none'}));
    }
    for (const {r,start,end,span,lane} of roots) {
      const y=12+lane*17,dy=seedOf(r.name)*6-3,mid=(start+end)/2,colour=hue(r.model);
      const d='M'+start+' '+y+' C'+mid+' '+(y-4)+' '+mid+' '+(y+dy+3)+' '+end+' '+(y+dy);
      const group=svg('g',{class:'day-root'}); group.dataset.name=r.name;
      const thickness=1.5+Math.min(6,Math.log1p(totalTokens(r))*.39);
      if (r.status==='failed') group.append(svg('path',{d,fill:'none',stroke:'#ee7c7c','stroke-width':thickness+3}));
      group.append(svg('path',{d,fill:'none',stroke:colour,'stroke-width':thickness,'stroke-linecap':'round'}));
      group.append(svg('path',{d,fill:'none',stroke:'transparent','stroke-width':13}));
      actions(group,r.name,r.tag+' · '+r.status+' · '+modelName(r)+' · '+r.started+' · '+num(r.seconds)+' s · '+num(totalTokens(r))+' tokens · '+r.waits+' waits');
      map.append(group);
      r.wait_marks.forEach((w,i)=>{
        const t=(Date.parse(w.when)-Date.parse(r.started))/1000, known=t>=0&&t<=span&&span>0;
        const f=known?t/span:(i+1)/(r.waits+1);
        const knot=svg('ellipse',{cx:start+(end-start)*f,cy:y+dy*f,rx:2.5,ry:3.7,fill:'#e7c46e'});
        actions(knot,r.name,r.tag+' · wait '+w.seconds+' s · '+(known?w.when:'time unavailable')); map.append(knot);
      });
    }
    line(map,0,base,width,base,'#373333');
    for (const c of checks) {
      const px=x(c.when),bud=svg('g');
      if (px<0 || px>width) continue;
      bud.append(svg('path',{d:'M'+px+' '+base+'q-3 4 -5 6',stroke:'#a57462',fill:'none'}),
        svg('circle',{cx:px-5,cy:base+6,r:2.6,fill:c.exit===0?'#d98a6c':'#ee7c7c'}));
      const desc=checksResult(c)+' · '+c.when+' · '+c.command;
      if (c.run) actions(bud,c.run,desc);
      else { bud.setAttribute('tabindex','0'); bud.setAttribute('aria-label',desc); bud.append(svg('title',{},desc)); }
      map.append(bud);
    }
    $('timeline').replaceChildren(map);
  });
  for (const g of $('timeline').querySelectorAll('.day-root')) g.classList.toggle('selected',g.dataset.name===selected);
}

function selectRun(name) {
  if (!state.runs.some(r => r.name === name)) return;
  selected = name; pinned = true; list(); timeline(); detail();
}
function enter(node) {
  if (motionEnabled && !document.hidden) node.animate(
    [{opacity:0,transform:'translateY(7px)'},{opacity:1,transform:'translateY(0)'}],{duration:320,easing:'ease-out'});
}
function runGlyph(r,maxSeconds) {
  const graphic=svg('svg',{viewBox:'0 0 250 24',preserveAspectRatio:'none',class:'run-glyph',role:'img',
    'aria-label':r.tag+' · '+r.buds.length+' steps · '+r.waits+' waits · '+r.seconds+' seconds'});
  graphic.style.width=(12+88*Math.log1p(r.seconds)/Math.log1p(Math.max(1,maxSeconds)))+'%';
  if (!r.has_brief && !r.buds.length && !r.has_report) return graphic;
  const y=t=>13-3*Math.sin(t*Math.PI*2+seedOf(r.name));
  const spine=Array.from({length:25},(_,i)=>[3+i*10,y(i/24)]);
  graphic.append(svg('path',{d:curve(spine),fill:'none',stroke:hue(r.model),'stroke-width':2}));
  const groups=new Map(), dots=new Map();
  r.buds.forEach((bud,i)=>{
    const t=(i+1)/(r.buds.length+1),x=3+240*t,h=(2+Math.min(6,Math.log1p(bud[1])))*(i%2?-1:1),base=y(t);
    const colour=budInk(bud);
    if (!groups.has(colour)) groups.set(colour,[]);
    groups.get(colour).push('M'+x.toFixed(2)+' '+base.toFixed(2)+'q1 '+(h*.6).toFixed(2)+' 4 '+h.toFixed(2));
    if (!dots.has(colour)) dots.set(colour,[]);
    dots.get(colour).push('M'+(x+4).toFixed(2)+' '+(base+h).toFixed(2)+'h.01');
  });
  for (const [stroke,paths] of groups) graphic.append(svg('path',{d:paths.join(' '),fill:'none',stroke,'stroke-width':1.8,'stroke-linecap':'round'}));
  for (const [stroke,paths] of dots) graphic.append(svg('path',{d:paths.join(' '),fill:'none',stroke,'stroke-width':3.7,'stroke-linecap':'round'}));
  r.wait_marks.forEach((w,i)=>{
    const t=(Date.parse(w.when)-Date.parse(r.started))/1000/r.seconds;
    const f=t>=0&&t<=1?t:(i+1)/(r.waits+1);
    graphic.append(svg('ellipse',{cx:3+240*f,cy:y(f),rx:2.5,ry:3.5,fill:'#e7c46e'}));
  });
  if (r.has_report) graphic.append(svg('circle',{cx:243,cy:y(1),r:3,fill:'#e8e8ea'}));
  return graphic;
}
const hourHeads = new Map();
function list() {
  const names = new Set(), visible = [];
  const threads = new Map(), activeHours = new Set();
  for (const r of [...state.runs].reverse()) {
    if (!threads.has(r.thread_root)) threads.set(r.thread_root,[]);
    threads.get(r.thread_root).push(r);
  }
  const maxSeconds = Math.max(1,...state.runs.map(r=>r.seconds));
  const ordered = [...threads.values()].sort((a,b)=>b[0].started.localeCompare(a[0].started));
  for (const thread of ordered) for (const r of thread) {
    names.add(r.name);
    if (!(filter === 'All' || filter.toLowerCase() === (filter === 'Failed' ? r.status : r.mode))) continue;
    let card = cards.get(r.name);
    const hour = thread[0].started.slice(0,13);
    if (!activeHours.has(hour)) {
      if (!hourHeads.has(hour)) hourHeads.set(hour,el('h3','hour-label',hour.slice(11)+':00 · '+hour.slice(0,10)));
      activeHours.add(hour); visible.push(hourHeads.get(hour));
    }
    const fresh = !card;
    if (fresh) { card = el('div','run-card'); cards.set(r.name,card); }
    card.classList.toggle('followup', Boolean(r.resumed_from));
    card.style.setProperty('--model',hue(r.model));
    if (fresh || (state.mode==='demo' && r.status==='running' && card.dataset.status==='ok')) enter(card);
    else if (card.dataset.status !== r.status && motionEnabled && !document.hidden) {
      card.animate([{backgroundColor:r.status==='failed' ? '#4f2c30' : '#294436'},{backgroundColor:'var(--panel)'}],650);
    }
    card.dataset.status=r.status;
    card.classList.toggle('selected', r.name === selected);
    changed(card, [r.tag, r.mode, r.model, r.effort, r.started, r.status, r.resumed_from,r.command_exits,
      r.has_report,r.revision,r.waits,r.tokens,Math.round(Math.log1p(r.seconds)*10),Math.round(Math.log1p(maxSeconds)*10)], () => {
      const hit = card.firstElementChild || el('button','card-hit');
      hit.setAttribute('aria-label','Inspect ' + r.tag); hit.onclick = () => selectRun(r.name);
      hit.title = 'Length shows duration on a log scale. Amber knots mark waits. Buds follow recorded steps. The pale tip marks the report. '+
        r.command_exits.filter(code=>code!=null && code!==0).length+' failed commands.';
      const top = el('div','row-top'), mid = el('div','row-centre'), bottom = el('div','row-bottom');
      top.append(el('strong','single-line',r.tag), status(r));
      mid.append(el('span','time',clockTime(r.started)),el('span','pill ' + r.mode,r.mode || 'Unknown mode'),
        el('span','', [modelName(r),r.effort].filter(Boolean).join(' · ')));
      const tokenBar = tokenSplit(r.tokens.input_tokens,r.tokens.output_tokens);
      hit.title+=' '+tokenBar.title;
      bottom.append(tokenBar,el('span','',compact(totalTokens(r))+' tokens'),el('span','row-metrics'));
      if (!hit.parentNode) card.append(hit);
      while (card.lastChild !== hit) card.lastChild.remove();
      card.append(top,mid,runGlyph(r,maxSeconds),bottom);
      if (r.resumed_from) {
        const resume = el('button','resume','Resumed from ' + r.resumed_from);
        resume.onclick = () => selectRun(r.resumed_from); card.append(resume);
      }
    });
    put(card.querySelector('.row-metrics'), duration(r.seconds) + ' · ' + r.waits + (r.waits === 1 ? ' wait' : ' waits'));
    card.firstChild.setAttribute('aria-pressed', String(r.name === selected));
    visible.push(card);
  }
  for (const key of cards.keys()) if (!names.has(key)) cards.delete(key);
  for (const key of hourHeads.keys()) if (!activeHours.has(key)) hourHeads.delete(key);
  const parent = $('run-list');
  if (!visible.length) { changed(parent, filter, () => parent.replaceChildren(el('p','empty','No matching runs.'))); return; }
  rendered.delete(parent);
  for (const [index, node] of visible.entries()) {
    if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] || null);
  }
  while (parent.children.length > visible.length) parent.lastChild.remove();
}

function inline(target, value) {
  const tokens = /(\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|\*[^*\n]+\*|_[^_\n]+_|\[[^\]\n]+\]\([^\n)]*\))/g;
  let start = 0;
  for (const match of value.matchAll(tokens)) {
    target.append(value.slice(start, match.index));
    const s = match[0];
    if (s.startsWith('[')) target.append(s.slice(1).replace(/\]\(/,' ('));
    else if (s.startsWith('**')) target.append(el('strong','',s.slice(2,-2)));
    else target.append(el(s.charCodeAt(0) === 96 ? 'code' : 'em','',s.slice(1,-1)));
    start = match.index + s.length;
  }
  target.append(value.slice(start));
}
function table(headers, rows, markdownCells = false, findings = false) {
  const wrap = el('div','table-wrap'), t = el('table'), head = t.createTHead().insertRow();
  if (findings) wrap.className = 'finding-stack';
  for (const name of headers) head.append(el('th','',name));
  const body = t.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const [index,value] of row.entries()) {
      const cell = tr.insertCell();
      if (markdownCells) inline(cell, value || '');
      else {
        const text = typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value ?? '');
        if (!findings) cell.textContent = text;
        else {
          const key = headers[index], level = text.toLowerCase();
          cell.className = key === 'title' ? 'finding-title' : key === 'severity' ? 'finding-severity' : '';
          cell.append(el('span','finding-key',key));
          cell.append(el('span',key === 'severity' ? 'severity '+(/critical|high|p[01]/.test(level) ? 'bad' : 'amber') : '',text));
        }
      }
    }
    if (findings && headers.includes('title') && headers.some(k=>k!=='title' && k!=='severity')) {
      tr.className = 'finding-folded';
      const toggle = el('button','fold finding-toggle','Show details');
      toggle.setAttribute('aria-expanded','false');
      toggle.onclick = () => {
        const open = toggle.getAttribute('aria-expanded') === 'false';
        tr.classList.toggle('finding-folded',!open); toggle.setAttribute('aria-expanded',String(open));
        put(toggle,open ? 'Fold details' : 'Show details');
      };
      tr.children[headers.indexOf('title')].append(toggle);
    }
  }
  wrap.append(t); return wrap;
}
function markdown(text) {
  const block = el('div','markdown'), lines = text.replace(/\r\n?/g,'\n').split('\n');
  const cells = line => line.trim().replace(/^\||\|$/g,'').split('|').map(s => s.trim());
  const heading = /^(#{1,6})\s+(.+)/, bullet = /^\s*([-*+]|\d+\.)\s+(.+)/;
  const fence = /^\s*(?:\x60{3}|~{3})/;
  const tableAt = i => lines[i]?.includes('|') && /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[i+1] || '');
  let i = 0;
  while (i < lines.length) {
    const line = lines[i++]; let match;
    if (!line.trim()) continue;
    if (fence.test(line)) {
      const code = [], marker = line.trim().slice(0,3);
      while (i < lines.length && !lines[i].trimStart().startsWith(marker)) code.push(lines[i++]);
      i++; block.append(el('pre','',code.join('\n')));
    } else if ((match = heading.exec(line))) {
      const node = el(match[1].length < 3 ? 'h4' : 'h5'); inline(node,match[2]); block.append(node);
    } else if (tableAt(i-1)) {
      const rows = []; i++;
      while (i < lines.length && lines[i].includes('|')) rows.push(cells(lines[i++]));
      block.append(table(cells(line), rows, true));
    } else if ((match = bullet.exec(line))) {
      const ordered = /\d/.test(match[1]), ul = el(ordered ? 'ol' : 'ul');
      do {
        const li = el('li'); inline(li, match[2]); ul.append(li);
        match = bullet.exec(lines[i] || '');
        if (!match || /\d/.test(match[1]) !== ordered) break;
        i++;
      } while (true);
      block.append(ul);
    } else {
      const words = [line];
      while (i < lines.length && lines[i].trim() && !heading.test(lines[i]) && !bullet.test(lines[i]) && !fence.test(lines[i]) && !tableAt(i)) words.push(lines[i++]);
      const p = el('p'); inline(p, words.join(' ')); block.append(p);
    }
  }
  return block;
}
function report(text) {
  let data;
  try { data = JSON.parse(text); } catch { return markdown(text); }
  const findings = Array.isArray(data) ? data : data?.findings;
  if (Array.isArray(findings) && findings.length && findings.every(f => f && typeof f === 'object' && !Array.isArray(f))) {
    const rows = findings.slice(0, 200), keys = new Set(), container = el('div');
    let cut = rows.length < findings.length;
    for (const row of rows) {
      for (const key of Object.keys(row)) {
        if (keys.size === 12 && !keys.has(key)) { cut = true; break; }
        keys.add(key);
      }
    }
    const headers = [...keys];
    container.append(table(headers, rows.map(f => headers.map(k => Object.hasOwn(f, k) ? f[k] : null)),false,true));
    if (cut) container.append(el('p','notice','Findings table limited to 200 rows and 12 columns.'));
    if (!Array.isArray(data)) {
      const {findings: omitted, ...rest} = data;
      if (Object.keys(rest).length) container.append(el('pre','',JSON.stringify(rest,null,2)));
    }
    return container;
  }
  return el('pre','',JSON.stringify(data,null,2));
}
function step(s) {
  const box = el('div','step'), title = el('div','command');
  title.append(glyph(s), el('span','',s.command || s.text || s.query || s.message || (s.type === 'file_change' ? 'File changes' : s.type)));
  box.append(title);
  for (const c of s.changes || []) {
    const kind = ({add:'Added',update:'Changed',delete:'Removed',remove:'Removed'})[c.kind] || c.kind;
    const path = el('div','file-path');
    path.append(el('span','pill '+(kind==='Removed' ? 'bad' : kind==='Added' ? 'good' : 'cyan'),kind),el('code','',c.path));
    box.append(path);
  }
  if (s.type === 'command_execution') {
    box.append(el('span','muted', s.exit_code == null ? (s.phase === 'started' ? 'Running' : 'Exit unavailable') : 'Exit ' + s.exit_code));
    const output = s.aggregated_output || '', lines = output.trimEnd().split(/\r?\n/);
    const preview = lines.slice(0,12).join('\n'), pre = el('pre','',preview);
    const fold = el('details','output-fold');
    if (output) { fold.append(el('summary','','Output · '+lines.length+' lines'),pre); box.append(fold); }
    if (lines.length > 12) {
      const toggle = el('button','fold','Show all ' + lines.length + ' lines');
      toggle.setAttribute('aria-expanded','false');
      toggle.onclick = () => {
        const expand = toggle.getAttribute('aria-expanded') === 'false';
        toggle.setAttribute('aria-expanded', String(expand));
        put(pre, expand ? output : preview); put(toggle, expand ? 'Fold output' : 'Show all ' + lines.length + ' lines');
      };
      fold.append(toggle);
    }
  }
  return box;
}
function part(label, icon, colour, direction) {
  const body = el('section','detail-part'), h = el('h4');
  h.append(el('span','section-icon ' + colour,icon),label,el('span','direction',direction)); body.append(h);
  return body;
}
let shownRun = '', parts = [], stepList, stepNotes, earlier, later;
function briefBubble(text) {
  const lines = text.trim().split(/\r?\n/), preview = lines.slice(0,4).join('\n').slice(0,420);
  if (preview === text.trim()) return markdown(text);
  const wrap = el('div'), previewNode = markdown(preview+'…'), toggle = el('button','fold','Read full brief');
  toggle.setAttribute('aria-expanded','false'); wrap.append(previewNode,toggle);
  toggle.onclick = () => {
    const open = toggle.getAttribute('aria-expanded') !== 'true';
    wrap.firstChild.replaceWith(open ? markdown(text) : markdown(preview+'…'));
    toggle.setAttribute('aria-expanded',String(open)); put(toggle,open ? 'Fold brief' : 'Read full brief');
  };
  return wrap;
}
function threadMessages(container,rows) {
  changed(container,rows,()=>container.replaceChildren(...rows.map(r=>{
    const turn = el('section','thread-turn'), open = el('button','fold',r.tag+' · '+clockTime(r.started)+' ↗');
    open.onclick = ()=>selectRun(r.name); turn.style.setProperty('--model',hue(r.model));
    const brief = part('Brief','→','clay','Claude → Codex'), reply = part('Report','←','cyan','Codex → Claude');
    brief.classList.add('brief-bubble'); reply.classList.add('report-bubble');
    brief.append(el('p','excerpt',r.brief || 'No brief recorded.')); reply.append(el('p','excerpt',r.report || 'No report recorded.'));
    turn.append(open,brief,reply); return turn;
  })));
}
function updateSteps(d) {
  for (const [index, item] of d.steps.entries()) {
    const previous = stepList.children[index], signature = JSON.stringify(item);
    if (previous && rendered.get(previous) === signature) continue;
    const node = step(item);
    rendered.set(node, signature);
    if (previous) previous.replaceWith(node);
    else stepList.append(node);
  }
  while (stepList.children.length > d.steps.length) stepList.lastChild.remove();
  changed(stepNotes, [d.steps.length === 0, d.wait_events, d.truncated.events, d.truncated.stderr, d.malformed_events], () => {
    stepNotes.replaceChildren();
    if (!d.steps.length) stepNotes.append(el('p','empty','No steps recorded.'));
    for (const w of d.wait_events) stepNotes.append(el('p','notice','OpenAI asked Codex to wait ' +
      num(w.seconds) + ' s' + (w.status ? ' · ' + w.status : '')));
    if (d.truncated.events) stepNotes.append(el('p','notice','Event stream reached the read limit.'));
    if (d.truncated.stderr) stepNotes.append(el('p','notice','Wait log reached the read limit.'));
    if (d.malformed_events) stepNotes.append(el('p','notice','Malformed event lines skipped: ' + d.malformed_events));
  });
}
function drawDetail(d) {
  if (shownRun !== d.name) {
    shownRun = d.name;
    parts = [part('Brief','→','clay','Claude → Codex'),part('Codex’s steps','›','cyan',''),
      part('Report','←','cyan','Codex → Claude'),part('Claude’s checks','✓','clay','')];
    parts[0].classList.add('brief-bubble'); parts[2].classList.add('report-bubble'); parts[3].classList.add('check-bubble');
    stepList = el('div','step-timeline'); stepNotes = el('div');
    const fold = el('details','work-fold'); fold.open = d.status==='running';
    fold.append(el('summary','','Work timeline'),stepList); parts[1].append(fold,stepNotes);
    earlier = el('div'); later = el('div'); $('detail-body').style.setProperty('--model',hue(d.model));
    $('detail-body').replaceChildren(earlier,...parts,later); $('detail-body').parentNode.scrollTop = 0;
  }
  function section(index, key, build) {
    changed(parts[index], key, () => {
      const body = parts[index]; body.replaceChildren(body.firstChild,...build());
    });
  }
  const blank = msg => el('p','empty',msg);
  const cut = label => el('p','notice',label + ' reached the read limit.');
  const before = d.related.filter(r=>r.started<d.started || (r.started===d.started && r.name<d.name));
  threadMessages(earlier,before); threadMessages(later,d.related.filter(r=>!before.includes(r)));
  section(0,[d.brief,d.truncated.brief],() => [d.brief ? briefBubble(d.brief) : blank('No brief recorded.'), ...(d.truncated.brief ? [cut('Brief')] : [])]);
  put(parts[1].querySelector('summary'),'Work timeline · '+d.steps.length+' steps');
  updateSteps(d);
  section(2,[d.report,d.status,d.truncated.report],() => [d.report ? report(d.report) : blank(
    d.status === 'running' ? 'Awaiting report.' : 'No report recorded.'), ...(d.truncated.report ? [cut('Report')] : [])]);
  section(3,d.check_events,() => d.check_events.length ? d.check_events.map(c => {
    const box = el('div','check-line'); box.append(el('span',c.exit===0 ? 'good' : 'bad',c.exit===0 ? '✓' : '!'),el('div','command',c.command),
      el('span',c.exit === 0 ? 'good' : 'bad', checksResult(c) + ' · ' + clockTime(c.when) + ' · ' + duration(c.seconds))); return box;
  }) : [blank('No checks recorded after this run.')]);
}
function statTiles(r) {
  const tiles = el('div','stat-tiles'), m = state.usage.medians;
  const entries = [['Duration','seconds',r.seconds,duration],['Tokens in','input_tokens',r.tokens.input_tokens,compact],
    ['Tokens out','output_tokens',r.tokens.output_tokens,compact],['Commands','commands',r.commands,num],
    ['Files changed','files_changed',r.files_changed,num],['Waits','waits',r.waits,num]];
  for (const [label,key,value,fmt] of entries) {
    const tile = el('div','stat-tile'), track = el('span','compare-track'), fill = el('i'), middle = m[key];
    fill.style.width = (middle ? Math.min(100,50*value/middle) : value ? 100 : 0)+'%';
    track.append(fill); track.title='Day median · '+(middle==null ? '—' : fmt(middle));
    tile.append(el('span','',label),el('strong','',value==null ? '—' : fmt(value)),track,el('small','','Med '+(middle==null ? '—' : fmt(middle))));
    if (key==='input_tokens' && value) tile.append(el('small','','Cached'),shareMeter('Cached input',r.tokens.cached_input_tokens||0,value));
    if (key==='output_tokens' && value) tile.append(el('small','','Reasoning'),shareMeter('Reasoning output',r.tokens.reasoning_output_tokens||0,value));
    tiles.append(tile);
  }
  return tiles;
}
async function detail() {
  const r = state.runs.find(row => row.name === selected);
  if (!r) {
    request?.abort(); detailKey = null; shownRun = '';
    $('detail-header').replaceChildren(); put($('detail-mode'),'');
    $('detail-body').replaceChildren(el('p','empty','Select a run to inspect its handoff.')); return;
  }
  const asked = r.model_asked && r.model_asked !== r.model ? 'requested ' + r.model_asked : '';
  put($('detail-mode'),[r.mode,modelName(r),r.effort,asked].filter(Boolean).join(' · '));
  changed($('detail-header'),[r.name,r.started,r.status,r.outcome,r.commands,r.files_changed,r.waits,r.tokens,Math.floor(r.seconds),state.usage.medians],() => {
    const title = el('div','detail-title'); title.append(el('h3','',r.tag),status(r));
    if (r.status === 'failed' && r.outcome) title.lastChild.append(' · ' + r.outcome);
    $('detail-header').style.setProperty('--model',hue(r.model)); $('detail-header').dataset.name=r.name;
    $('detail-header').replaceChildren(title,statTiles(r));
  });
  const key = JSON.stringify([r.name,r.revision,r.status,state.checks.filter(c => c.run === r.name),
    state.runs.filter(other=>other.thread_root===r.thread_root).map(other=>[other.name,other.revision])]);
  if (key === detailKey) return;
  detailKey = key; request?.abort();
  if (state.initial_detail?.name === r.name) { drawDetail(state.initial_detail); return; }
  request = new AbortController();
  if (shownRun !== r.name) {
    shownRun = ''; $('detail-body').replaceChildren(el('p','empty','Reading run…'));
  }
  try {
    const response = await fetch('/api/run/' + encodeURIComponent(r.name), {signal:request.signal});
    if (!response.ok) throw Error();
    const d = await response.json();
    if (detailKey === key) drawDetail(d);
  } catch (error) {
    if (error.name !== 'AbortError' && detailKey === key) {
      detailKey = null; shownRun = '';
      const retry = el('button','fold','Retry'); retry.onclick = detail;
      $('detail-body').replaceChildren(el('p','empty','Run detail unavailable.'),retry);
    }
  }
}
function footer() {
  const groups = state.totals.by_model;
  changed($('model-stats'), groups, () => {
    const lines = [];
    for (const [model, v] of Object.entries(groups)) {
      const line = el('div');
      line.append(el('strong','',model), ' · ' + v.runs + ' runs · ' + compact(v.tokens_in + v.tokens_out) + ' tokens · median ' + duration(v.median_seconds));
      lines.push(line);
    }
    $('model-stats').replaceChildren(...lines);
  });
  put($('throttle-stats'), 'Throttling · ' + state.totals.waits + ' waits · longest ' + duration(state.totals.longest_wait));
  changed($('lab-info'), [state.selftest.codex_version,state.lab,state.notices], () => $('lab-info').replaceChildren(
    el('div','','Codex ' + (state.selftest.codex_version || 'version unavailable')), el('div','',state.lab),
    ...state.notices.map(note => el('p','notice',note))));
}
document.querySelectorAll('.filters button').forEach(b => b.onclick = () => {
  filter = b.textContent;
  document.querySelectorAll('.filters button').forEach(s => s.setAttribute('aria-pressed', String(s === b)));
  if (state) list();
});
const stream = new EventSource('/api/events');
stream.addEventListener('state', event => {
  state = JSON.parse(event.data); observed = performance.now();
  snapshotSeconds=Date.parse(state.now)/1000;
  currentHero = state.runs.find(row => row.name === state.hero);
  liveRates.clear();
  for (const r of state.runs) if (r.status==='running') liveRates.set(r.name,r);
  if (!pinned || !state.runs.some(r => r.name === selected)) selected = state.hero;
  put($('connection'), 'Connected'); $('connection-dot').className = 'dot online';
  if (!document.hidden) renderState();
});
function renderState() {
  header(); hero(); updateGrowth(); timeline(); usageView(); list(); detail(); footer();
}
document.addEventListener('visibilitychange',()=>{ if (state && !document.hidden) renderState(); });
stream.onerror = () => {
  liveRates.clear(); thinking=false;
  put($('connection'),'Reconnecting'); $('connection-dot').className = 'dot offline';
};
setInterval(timers, 1000);
