'use strict';

const ink = {sol:'#6cc4d9', astra:'#8fa4f5', other:'#92b9bf'};
const bands = ['fresh','cached','output','reasoning'];
const strength = [.85,.38,1,.58];
const efforts = ['low','medium','high','xhigh','max','ultra'];
const counters = new WeakMap();
const hue = name => name?.includes('astra') ? ink.astra : name?.includes('sol') ? ink.sol : ink.other;
const percent = ratio => ratio == null ? '—' : num(ratio * 100) + '%';
const shortModel = name => name.endsWith('-sol') ? 'Sol' : name.endsWith('-astra') ? 'Astra' : name;

function roll(node, value, format = compact) {
  let counter = counters.get(node);
  if (counter?.target === value) return;
  const start = counter?.current ?? value, since = performance.now();
  if (counter) cancelAnimationFrame(counter.frame);
  counter = {target:value, current:start};
  counters.set(node,counter);
  if (start === value) { put(node,format(value)); return; }
  function tick(now) {
    const t = document.hidden || !motionEnabled ? 1 : Math.min(1,(now-since)/600);
    counter.current = value + (start-value) * (1-t)**3;
    put(node,format(Math.round(counter.current)));
    if (t < 1 && node.isConnected) counter.frame = requestAnimationFrame(tick);
  }
  tick(since);
}

function svg(tag, attrs = {}, value) {
  const node = document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,String(v));
  if (value != null) node.textContent = value;
  return node;
}
function plot(width,height,label) {
  return svg('svg',{viewBox:'0 0 ' + width + ' ' + height, 'aria-label':label,role:'group',class:'usage-plot'});
}
function label(chart,x,y,text,anchor = 'start') {
  chart.append(svg('text',{x,y,'text-anchor':anchor},text));
}
function line(chart,x1,y1,x2,y2,colour = '#343940') {
  chart.append(svg('line',{x1,y1,x2,y2,stroke:colour,'stroke-width':1}));
}
function actions(node,name,description,feedback) {
  node.setAttribute('tabindex','0'); node.setAttribute('role','button'); node.setAttribute('aria-label',description);
  node.append(svg('title',{},description));
  node.onclick = () => selectRun(name);
  node.onkeydown = e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectRun(name); }
  };
  if (feedback) node.onfocus = node.onpointerenter = () => put(feedback,description);
}
function curve(points) {
  let path = '';
  for (let i=0; i<points.length; i++) {
    const [x,y] = points[i];
    if (!i) { path = 'M'+x+' '+y; continue; }
    const [px,py] = points[i-1], mid = (px+x)/2;
    path += ' C'+mid+' '+py+' '+mid+' '+y+' '+x+' '+y;
  }
  return path;
}
function secondsOfDay(when) {
  const [h,m,s] = when.slice(11,19).split(':').map(Number);
  return h*3600+m*60+s;
}
function tokenStream(series) {
  const parent = $('token-chart'), legend = $('token-legend');
  if (!series.length) { parent.replaceChildren(el('p','empty','No runs this day.')); legend.replaceChildren(); return; }
  const chart = plot(560,142,'Tokens per run by model and token type');
  const feedback = el('div','chart-feedback','');
  const total = p => bands.reduce((n,b) => n+p[b],0);
  const peak = Math.max(1,...series.map(total)), times = series.map(p => secondsOfDay(p.when));
  const start = Math.floor(Math.min(...times)/3600)*3600, end = Math.max(start+3600,Math.ceil(Math.max(...times)/3600)*3600);
  const X = t => 43+508*(t-start)/(end-start), Y = n => 116-98*n/peak;
  for (const f of [0,.5,1]) { line(chart,43,Y(f*peak),551,Y(f*peak)); label(chart,37,Y(f*peak)+4,compact(f*peak),'end'); }
  for (const t of [start,(end+start)/2,end]) {
    const time = String(Math.floor(t/3600)).padStart(2,'0') + ':' + String(Math.floor(t/60)%60).padStart(2,'0');
    label(chart,X(t),137,time,t === end ? 'end' : t === start ? 'start' : 'middle');
  }
  // Shared control points keep every band above the one beneath it.
  const xs = [X(start),...times.map(X),X(end)], heights = xs.map(() => 0);
  const definitions=svg('defs');chart.append(definitions);
  for (const [m,model] of [...new Set(series.map(p=>p.model))].entries()) {
    const id='stream-hue-'+m, gradient=svg('linearGradient',{id,x1:'0%',y1:'0%',x2:'0%',y2:'100%'});
    gradient.append(svg('stop',{offset:'0%','stop-color':hue(model)}),
      svg('stop',{offset:'100%','stop-color':hue(model),'stop-opacity':.66}));
    definitions.append(gradient);
    for (const [index,b] of bands.entries()) {
      const lower = xs.map((x,i)=>[x,Y(heights[i])]);
      series.forEach((p,i)=>{ if (p.model === model) heights[i+1] += p[b]; });
      const upper = xs.map((x,i)=>[x,Y(heights[i])]);
      chart.append(svg('path',{d:curve(upper)+' '+curve(lower.reverse()).replace('M','L')+' Z',
        fill:'url(#'+id+')','fill-opacity':strength[index],stroke:hue(model),'stroke-width':.4}));
    }
  }
  const names = new Map(state.runs.map(r=>[r.name,r.tag]));
  series.forEach((p,i)=>{
    const x = X(times[i]), left = i ? (x+X(times[i-1]))/2 : X(start);
    const right = i+1<times.length ? (x+X(times[i+1]))/2 : X(end);
    chart.append(svg('circle',{cx:x,cy:Y(total(p)),r:2.2,fill:hue(p.model)}));
    const hit = svg('rect',{x:left,y:10,width:Math.max(1,right-left),height:107,fill:'transparent',class:'chart-hit'});
    actions(hit,p.name,clockTime(p.when)+' · '+names.get(p.name)+' · '+shortModel(p.model)+' · '+compact(total(p))+' tokens',feedback);
    hit.firstChild.textContent += ' · '+bands.map(b=>b+' '+num(p[b])).join(' · ');
    chart.append(hit);
  });
  const latest = series.at(-1);
  put(feedback,clockTime(latest.when)+' · '+names.get(latest.name)+' · '+shortModel(latest.model)+' · '+compact(total(latest))+' tokens');
  parent.replaceChildren(chart,feedback);
  legend.replaceChildren(...['Fresh input','Cached input','Output','Reasoning'].map((text,i)=>{
    const item = el('span','',text), dot = el('i'); dot.style.opacity = strength[i]; item.prepend(dot); return item;
  }));
}

const effortInk = ['#4f667c','#658298','#779caf','#93b9bf','#afd2c5','#d0dfbd'];
function stackedBar(label, parts) {
  const bar = el('span','stacked-bar');
  const total = parts.reduce((sum,p)=>sum+p.value,0);
  const descriptions = [];
  for (const {name,value,colour} of parts) {
    const detail = name+' · '+value.toLocaleString('en-AU')+' of '+total.toLocaleString('en-AU')+
      (total ? ' ('+percent(value/total)+')' : '');
    descriptions.push(detail);
    if (!value) continue;
    const piece = el('i');
    piece.style.flexGrow = String(value);
    piece.style.backgroundColor = colour;
    piece.title = detail;
    bar.append(piece);
  }
  bar.title = label+' · '+descriptions.join(' · ');
  bar.setAttribute('role','img'); bar.setAttribute('aria-label',bar.title);
  return bar;
}
function tokenSplit(input=0,output=0) {
  return stackedBar('Token mix',[{name:'Input',value:input,colour:'var(--model, var(--sol))'},
    {name:'Output',value:output,colour:'#d9ddd4'}]);
}
function effortParts(counts) {
  return [...new Set([...efforts,...Object.keys(counts)])].filter(name=>counts[name]>0)
    .map(name=>({name,value:counts[name],colour:effortInk[efforts.indexOf(name)]||'#8b8990'}));
}
function colourKey(parts) {
  return parts.map(({name,colour})=>{
    const item=el('span','',name), dot=el('i');
    dot.style.backgroundColor=colour; item.prepend(dot); return item;
  });
}
function shareMeter(label,part,total) {
  const wrap = el('span','share-meter'), fill = el('i');
  fill.style.width = (total ? 100*Math.min(1,part/total) : 0)+'%';
  wrap.append(fill);
  wrap.title = label+' · '+part+' of '+total+' · '+percent(total ? part/total : null);
  wrap.setAttribute('role','img'); wrap.setAttribute('aria-label',wrap.title);
  return wrap;
}
function gauge(label,ratio,centre,description,dial=false) {
  const wrap = el('div','gauge'), chart = svg('svg',{viewBox:'0 0 54 48',role:'img','aria-label':description});
  chart.append(svg('title',{},description));
  const d = dial ? 'M8 36 A19 19 0 0 1 46 36' : 'M27 4 a19 19 0 1 1 -.01 0';
  const shape = {d,fill:'none','stroke-width':3.5,pathLength:100};
  chart.append(svg('path',{...shape,stroke:'#323941'}));
  if (ratio>0) chart.append(svg('path',{...shape,stroke:'var(--model)','stroke-dasharray':Math.min(100,100*ratio)+' 100'}));
  chart.append(svg('text',{x:27,y:dial?34:27,'text-anchor':'middle'},centre));
  wrap.title=description; wrap.append(chart,el('span','',label)); return wrap;
}
function modelCard(name,m,card,longest) {
  if (!card) {
    card = el('article','panel usage-panel model-card');
    card.style.setProperty('--model',hue(name)); card.dataset.model = name;
    const head = el('div','model-title'); head.append(el('i'),el('h3','',shortModel(name)),el('span','muted',name === shortModel(name) ? '' : name));
    const numbers = el('div','model-numbers');
    for (const [key,text] of [['tokens_in','Tokens in'],['tokens_out','Tokens out']]) {
      const col = el('div'); col.append(el('span','micro',text),el('strong',key)); numbers.append(col);
    }
    card.append(head,numbers,el('div','model-split'),el('div','model-rates'),el('div','reasoning'),
      el('div','effort-mix'),el('div','effort-key'),el('div','model-waits'));
  }
  roll(card.querySelector('.tokens_in'),m?.tokens_in ?? 0); roll(card.querySelector('.tokens_out'),m?.tokens_out ?? 0);
  changed(card,[m,longest],()=>{
    card.querySelector('.model-split').replaceChildren(tokenSplit(m?.tokens_in,m?.tokens_out));
    card.querySelector('.model-rates').replaceChildren(
      gauge('Cache hit',m?.cache_hit_rate,percent(m?.cache_hit_rate),'Cached input · '+(m?.cached||0)+' of '+(m?.tokens_in||0)+' tokens'),
      gauge('Success',m?.success_rate,percent(m?.success_rate),(m?.succeeded||0)+' of '+(m?.finished||0)+' finished runs succeeded'),
      gauge('Median time',longest ? m?.median_seconds/longest : 0,
        m?.median_seconds == null ? '—' : m.median_seconds>=60 ? num(m.median_seconds/60)+'m' : num(m.median_seconds)+'s',
        'Median '+(m?.median_seconds ?? '—')+' s · longest run today '+longest+' s',true));
    card.querySelector('.reasoning').replaceChildren('Reasoning',shareMeter('Reasoning tokens',m?.reasoning||0,m?.tokens_out||0));
    const mix = effortParts(m?.effort||{});
    card.querySelector('.effort-mix').replaceChildren('Effort',stackedBar('Effort',mix));
    card.querySelector('.effort-key').replaceChildren(...colourKey(mix));
    const waits = m?.waits||0, pips=el('span','wait-pips');
    const units=Math.max(1,Math.ceil(waits/16));
    for (let i=0;i<waits;i+=units) {
      const pip=el('i'); pip.style.opacity=String(Math.min(1,(waits-i)/units)); pips.append(pip);
    }
    pips.title = waits+' OpenAI waits · longest '+(m?.longest_wait||0)+' s'+(units>1?' · '+units+' waits per full pip':'');
    card.querySelector('.model-waits').title=pips.title;
    card.querySelector('.model-waits').replaceChildren(el('span','','OpenAI waits'),pips,
      el('span','wait-count',String(waits)),el('span','model-count',(m?.runs||0)+' runs'));
  });
  return card;
}
function planChart(history) {
  const series = history.filter(h=>h.window.toLowerCase()==='weekly'), parent = $('plan-chart');
  if (!series.length) { parent.replaceChildren(el('p','empty','No weekly readings this day.')); return; }
  const last = series.at(-1), chart = plot(300,52,'Weekly allowance readings over time');
  const stamps = series.map(p=>Date.parse(p.when)), span = Math.max(1,stamps.at(-1)-stamps[0]);
  const low = Math.min(...series.map(p=>p.percent)), high = Math.max(...series.map(p=>p.percent));
  const points = series.map((p,i)=>[6+288*(stamps[i]-stamps[0])/span,38-29*(p.percent-low)/Math.max(high-low,.1)]);
  chart.append(svg('path',{d:curve(points),fill:'none',stroke:ink.sol,'stroke-width':2}));
  points.forEach(([cx,cy],i)=>{
    const point = svg('circle',{cx,cy,r:3,fill:ink.sol}); point.append(svg('title',{},clockTime(series[i].when)+' · '+series[i].percent+'%')); chart.append(point);
  });
  const val = el('div','readout'); val.append(el('strong','',num(last.percent)+'%'), ' used');
  const reset = el('div','muted','Resets '+last.resets);
  reset.id='plan-reset'; reset.dataset.at=last.reset_at||''; reset.dataset.label=reset.textContent;
  parent.replaceChildren(val,shareMeter('Weekly allowance used',last.percent,100),chart,reset);
}
function handbacks(usage) {
  const data = usage.handbacks, parent = $('word-chart'), chart = plot(310,102,'Brief words horizontally and report words vertically');
  const maxX = Math.max(1,...data.map(p=>p.brief)), maxY = Math.max(550,...data.map(p=>p.report || 0));
  const X = n=>35+263*n/maxX, Y = n=>72-64*n/maxY;
  chart.append(svg('rect',{x:35,y:Y(500),width:263,height:Y(150)-Y(500),fill:'#7fcfa32b'}));
  line(chart,35,72,298,72); label(chart,30,Y(500)+3,'500','end'); label(chart,30,Y(150)+4,'150','end');
  label(chart,35,99,'0'); label(chart,298,99,num(maxX)+' brief words','end');
  const byName = new Map(state.runs.map(r=>[r.name,r]));
  for (const point of data) {
    const r = byName.get(point.name), dot = svg('circle',{cx:X(point.brief),cy:point.report == null ? 81 : Y(point.report),
      r:3.6,fill:point.report == null ? 'none' : hue(r.model),stroke:hue(r.model),class:'chart-hit'});
    actions(dot,r.name,r.tag+' · '+point.brief+' brief words · '+(point.report ?? 'no')+' report words'); chart.append(dot);
  }
  const summary=el('div','chart-summary','Median words');
  const parts=[{name:'Brief',value:usage.median_brief_words,colour:'var(--clay)'},
    {name:'Report',value:usage.median_report_words,colour:'var(--sol)'}];
  const split=stackedBar('Median words',parts.filter(p=>p.value!=null));
  const key=el('span','colour-key');key.append(...colourKey(parts));
  summary.append(split,key);
  if (usage.median_report_words==null) summary.title='No returned report median';
  parent.replaceChildren(summary,chart,
    el('div','muted','Guide · 150–500 report words'+(data.some(p=>p.report==null) ? ' · Hollow = no report' : '')));
}
function usageView() {
  const u = state.usage, groups = state.totals.by_model;
  put($('usage-day'),$('day').textContent); roll($('day-tokens'),state.totals.tokens_in+state.totals.tokens_out);
  changed($('token-chart'),u.token_series,()=>tokenStream(u.token_series));
  const parent = $('model-cards'), old = new Map([...parent.children].map(c=>[c.dataset.model,c]));
  const models = Object.keys(groups);
  for (const kind of ['sol','astra']) if (!models.some(name=>name.includes(kind))) models.push('gpt-6.2-'+kind);
  for (const [i,name] of models.sort((a,b)=>shortModel(b).localeCompare(shortModel(a))).entries()) {
    const card = modelCard(name,groups[name],old.get(name),state.totals.longest_seconds);
    if (parent.children[i] !== card) parent.insertBefore(card,parent.children[i] || null);
  }
  while (parent.children.length > models.length) parent.lastChild.remove();
  changed($('plan-chart'),u.allowance_history,()=>planChart(u.allowance_history));
  changed($('word-chart'),u.handbacks,()=>handbacks(u));
  changed($('session-list'),u.sessions,()=>{
    const types=[{name:'Brief',colour:'var(--clay)'},{name:'Resume',colour:'#e6bea9'},{name:'Check',colour:'var(--ok)'}];
    const key=el('div','colour-key');key.append(...colourKey(types));
    const rows=u.sessions.map(s=>{
      const row=el('div','session-row'), values=[s.briefs-s.followups,s.followups,s.checks];
      const bar=stackedBar('Claude actions',types.map((p,i)=>({...p,value:values[i]})));
      row.append(el('span','',s.session??'Unrecorded'),bar,el('b','',num(s.briefs+s.checks)));
      row.title=s.briefs+' briefs including '+s.followups+' resumes · '+s.checks+' checks';
      return row;
    });
    $('session-list').replaceChildren(key,...rows);
  });
  motionState();
}

let frameId = 0, lastDraw = 0, motionReady = false;
function pulse(delta) {
  const canvas = $('pulse'), w = Math.round(canvas.clientWidth), h = 24, dpi = window.devicePixelRatio || 1;
  if (!w) return;
  if (canvas.width !== Math.round(w*dpi) || canvas.height !== Math.round(h*dpi)) {
    canvas.width = Math.round(w*dpi); canvas.height = Math.round(h*dpi);
  }
  const ctx = canvas.getContext('2d'), a = state.activity, max = Math.max(2,...a.bins);
  ctx.setTransform(dpi,0,0,dpi,0,0); ctx.clearRect(0,0,w,h);
  ctx.beginPath(); ctx.moveTo(0,h-2);
  a.bins.forEach((n,i)=>ctx.lineTo((i+1-(a.phase+delta)/10)*w/180,h-2-(h-5)*n/max));
  ctx.lineTo(w,h-2); ctx.strokeStyle = ink.sol; ctx.lineWidth = 1.2; ctx.stroke();
}
function stopMotion() {
  cancelAnimationFrame(frameId); frameId = 0; lastDraw = 0;
}
function animatePulse(now) {
  frameId = 0;
  if (document.hidden || !motionEnabled) return;
  if (now-lastDraw >= 100) { pulse(Math.max(0,(now-observed)/1000)); lastDraw = now; }
  frameId = requestAnimationFrame(animatePulse);
}
function motionState() {
  if (!motionReady) {
    document.addEventListener('visibilitychange',motionState); document.addEventListener('motionchange',motionState);
    motionReady = true;
  }
  if (document.hidden) { stopMotion(); return; }
  put($('pulse-caption'),state.mode === 'demo' ? 'Replay activity · last 30 min' : 'Activity · last 30 min');
  put($('pulse-rate'),state.activity.per_minute+' events/min');
  if (!motionEnabled) { stopMotion(); pulse(0); }
  else if (!frameId) { pulse(0); frameId = requestAnimationFrame(animatePulse); }
}
