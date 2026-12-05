'use strict';

// Geometry is stable for the lifetime of a run. Resumes sample their parent's
// actual curve, including when the original brief was sent on an earlier day.
const tau = 2*Math.PI;
const clamp01 = x => Math.max(0,Math.min(1,x));
function seedOf(text) {
  let n=2166136261;
  for (const c of text) n=Math.imul(n^c.charCodeAt(0),16777619);
  return (n>>>0)/4294967296;
}
function noise(x,seed) {
  const sample = i => { const n=Math.sin(i*127.1+seed*311.7)*43758.5453; return n-Math.floor(n); };
  const i=Math.floor(x), t=x-i, smooth=t*t*(3-2*t);
  return (sample(i)*(1-smooth)+sample(i+1)*smooth)*2-1;
}
function spring(t) {
  t=clamp01(t);
  return (1-(1+7*t)*Math.exp(-7*t))/(1-8*Math.exp(-7));
}
function budInk([kind,,exit]) {
  if (kind==='command_execution') return exit==null ? '#b2b8c3' : exit===0 ? '#7fcfa3' : '#ee7c7c';
  return ({file_change:'#8fa4f5',web_search:'#e7c46e',agent_message:'#9ed9e3',error:'#ee7c7c'})[kind];
}
function blend(a,b,f) {
  const rgb=[1,3,5].map(i=>Math.round(parseInt(a.slice(i,i+2),16)*(1-f)+parseInt(b.slice(i,i+2),16)*f));
  return 'rgb('+rgb.join(',')+')';
}
function cellBox(w,h,right) {
  const radius=Math.min(w*.131,h*.35,103);
  return {x:w*(right ? .85 : .15),y:h*.51,rx:radius,ry:radius};
}
function along(branch,t) {
  const p=branch.points, scaled=clamp01(t)*(p.length-1), i=Math.min(p.length-2,Math.floor(scaled)), f=scaled-i;
  return {x:p[i].x+(p[i+1].x-p[i].x)*f,y:p[i].y+(p[i+1].y-p[i].y)*f};
}
function stem(row,parent,w,h) {
  const seed=seedOf(row.name), a=cellBox(w,h,false), b=cellBox(w,h,true);
  const joint=.28+.35*seed, from=parent ? along(parent,joint) : {x:a.x+a.rx*.69,y:a.y+(seed-.5)*a.ry*.88};
  const to={x:b.x-b.rx*.82,y:b.y+(.5-seed)*b.ry*.82}, dx=to.x-from.x;
  const arch=(seed-.5)*h*1.05, tilt=noise(1,seed)*h*.17;
  const points=[];
  for (let j=0;j<=48;j++) {
    const t=j/48, q=1-t;
    const y=q*q*q*from.y+3*q*q*t*(from.y+arch+tilt)+3*q*t*t*(to.y+arch-tilt)+t*t*t*to.y;
    points.push({x:from.x+dx*t,y:y+Math.sin(Math.PI*t)*noise(t*6,seed)*2.5});
  }
  return {row,seed,joint,parent,points};
}
function vein(ctx,b,progress,width,colour) {
  const last=clamp01(progress)*(b.points.length-1);
  if (!last) return;
  const edge=i=>width*(1.25-.9*i/48+.16*noise(i/5,b.seed));
  ctx.beginPath();ctx.moveTo(b.points[0].x,b.points[0].y-edge(0));
  for (let i=1;i<last;i++) ctx.lineTo(b.points[i].x,b.points[i].y-edge(i));
  const tip=along(b,progress);ctx.lineTo(tip.x,tip.y);
  for (let i=Math.ceil(last)-1;i>=0;i--) ctx.lineTo(b.points[i].x,b.points[i].y+edge(i));
  ctx.closePath();ctx.fillStyle=colour;ctx.fill();
}
function budPoint(b,index) {
  const [kind,weight]=b.row.buds[index];
  const position=.11+.78*((index*.61803399+b.seed*.34)%1), p=along(b,position);
  const radius=Math.min(6.6,1.8+Math.log1p(weight)*(kind==='file_change' ? 1.6 : .45));
  const dir=index%2 ? -1 : 1;
  return {x:p.x+4+radius,y:p.y+dir*(5+radius*1.5),base:p,radius,position};
}
function circle(ctx,x,y,r,fill) {
  ctx.beginPath();ctx.arc(x,y,r,0,tau);ctx.fillStyle=fill;ctx.fill();
}
function sprout(ctx,p,size,colour) {
  const x=p.base.x+(p.x-p.base.x)*size,y=p.base.y+(p.y-p.base.y)*size;
  ctx.beginPath();ctx.moveTo(p.base.x,p.base.y);ctx.quadraticCurveTo(p.base.x+1,y,x,y);
  ctx.strokeStyle=colour;ctx.lineWidth=1;ctx.stroke();circle(ctx,x,y,p.radius*size,colour);
}
function breathPeriod(stamp,now) {
  const rest=stamp==null ? 1 : clamp01((now-stamp)/1800);
  return 3+11*rest;
}
function orb(ctx,c,phase,colour,shimmer) {
  const r=c.rx*(1+.009*Math.sin(tau*phase));
  for (const shift of [0,.5]) {
    const t=(phase+shift)%1;
    ctx.beginPath();ctx.arc(c.x,c.y,r*(1+.34*t),0,tau);
    ctx.globalAlpha=.22*(1-t);ctx.strokeStyle=colour;ctx.lineWidth=1;ctx.stroke();
  }
  ctx.globalAlpha=1;
  const x=c.x+r*(-.25+.25*Math.sin(shimmer)), y=c.y-r*.25;
  const body=ctx.createRadialGradient(x,y,0,c.x,c.y,r);
  body.addColorStop(0,shimmer ? colour+'65' : colour+'48');
  body.addColorStop(.72,'#1b2027');body.addColorStop(1,'#242a31');
  // An opaque undercoat keeps the edges of tendrils behind the nucleus.
  circle(ctx,c.x,c.y,r,'#14181d'); circle(ctx,c.x,c.y,r,body);
  ctx.strokeStyle=colour+'bd';ctx.lineWidth=1.25;ctx.stroke();
}

function growthRows(snapshot) {
  const byName=new Map(snapshot.runs.map(r=>[r.name,r])), keep=new Set();
  for (let r of snapshot.runs) {
    if (!r.started.startsWith(snapshot.day) && !snapshot.live.includes(r.name)) continue;
    while (r && !keep.has(r.name)) { keep.add(r.name);r=byName.get(r.resumed_from); }
  }
  return [...keep].map(n=>byName.get(n)).filter(r=>r.has_brief || r.buds.length || r.has_report)
    .sort((a,b)=>a.started.localeCompare(b.started)||a.name.localeCompare(b.name));
}
function makeGrowth(canvas) {
  const ctx=canvas.getContext('2d'), cached=document.createElement('canvas'), layer=cached.getContext('2d');
  const archive=document.createElement('canvas'), history=archive.getContext('2d');
  const imprint=document.createElement('canvas'), permanent=imprint.getContext('2d');
  const info=$('growth-readout'), bins=new Map(), animations=new Map();
  let branches=[], prior=new Map(), particles=[], seen=false, key='', frame=0, width=0,height=0,dpi=1;
  let hits=[], selectedHit=null, onScreen=true, lastT=0, pulseTime=0, archiveKey='', settling=false, timer=0;
  let archiveAt=0,flow=0,claudePhase=0,codexPhase=0;
  const moving=()=>!document.hidden && onScreen && motionEnabled;
  function addHit(b,p,text) {
    const hit={b,x:p.x,y:p.y,text};
    const bin=Math.floor(p.x/20)+','+Math.floor(p.y/20);
    if (!bins.has(bin)) bins.set(bin,[]);
    bins.get(bin).push(hit);return hit;
  }
  function checkPoint(b,i) {
    const c=cellBox(width,height,false), seed=seedOf(b.row.name+'/'+i);
    const a=-1.38+2.76*seed, x=c.x+c.rx*Math.cos(a),y=c.y+c.ry*Math.sin(a);
    return {base:{x:x-5,y},x:x+7+seed*8,y:y+(seed-.5)*15,radius:3};
  }
  function describe(b) {
    const r=b.row;
    return r.tag+' · '+r.status+' · '+modelName(r)+' · '+r.seconds+' s · '+num(totalTokens(r))+' tokens'+
      (r.resumed_from ? ' · resumed from '+r.resumed_from : '');
  }
  function indexScene() {
    bins.clear();hits=[];
    for (const b of branches) {
      const group=[addHit(b,along(b,.5),describe(b))];
      for (let j=3;j<47;j+=2) addHit(b,b.points[j],group[0].text);
      b.budPoints=b.row.buds.map((s,i)=>{
        const p=budPoint(b,i), unit=s[0]==='file_change' ? ' files' : ' characters';
        group.push(addHit(b,p,b.row.tag+' · step '+(i+1)+' · '+s[0]+' · '+s[1]+unit+(s[2]==null ? '' : ' · exit '+s[2])));
        return p;
      });
      b.waitPoints=b.row.wait_marks.map((w,i)=>{
        const fraction=(Date.parse(w.when)-Date.parse(b.row.started))/1000/b.row.seconds;
        const f=b.row.current_wait && i===b.row.waits-1 ? .87 :
          .12+.74*(fraction>=0 && fraction<=1 ? fraction : (i+1)/(b.row.waits+1));
        const p=along(b,f);
        group.push(addHit(b,p,b.row.tag+' · OpenAI wait · '+w.seconds+' s · '+(w.status||'status unavailable')));
        return p;
      });
      b.checks.forEach((c,i)=>group.push(addHit(b,checkPoint(b,i),b.row.tag+' · '+checksResult(c)+' · '+c.when+' · '+c.command)));
      hits.push(group);
    }
  }
  function paintBranch(target,b,progress,buds,checks,base=false) {
    const r=b.row, age=Math.max(0,(archiveAt-Date.parse(r.ended||r.started)/1000)/3600);
    const active=r.status==='running', youth=active ? 1 : Math.exp(-age*.55);
    const alpha=active ? .94 : (base ? .2 : .6*youth)/Math.max(1,Math.log10(branches.length+1)*.85);
    target.save();target.globalAlpha=alpha;
    const colour=base ? blend(hue(r.model),'#687680',.68) : hue(r.model);
    const weight=(1+Math.min(2.4,Math.log1p(totalTokens(r))*.16))*(base ? .6 : 1);
    vein(target,b,progress,weight,colour);
    for (let i=0;i<buds;i++) sprout(target,b.budPoints[i],1,budInk(r.buds[i]));
    for (const p of b.waitPoints) circle(target,p.x,p.y,2.6,'#e7c46e');
    for (let i=0;i<checks;i++) sprout(target,checkPoint(b,i),1,b.checks[i].exit===0 ? '#d98a6c' : '#ee7c7c');
    target.restore();
  }
  function bake() {
    const settled=branches.filter(b=>b.row.status!=='running'&&!animations.has(b.row.name));
    const signature=JSON.stringify([width,height,dpi,branches.length,
      settled.map(b=>[b.row.name,b.row.revision,b.checks.length,b.parent?.row.name])]);
    if (signature!==archiveKey) {
      archiveKey=signature;archiveAt=snapshotSeconds+(performance.now()-observed)/1000;
      history.clearRect(0,0,width,height);permanent.clearRect(0,0,width,height);
      for (const b of settled) {
        paintBranch(permanent,b,1,b.row.buds.length,b.checks.length,true);
        paintBranch(history,b,1,b.row.buds.length,b.checks.length);
      }
    }
    layer.clearRect(0,0,width,height);
    layer.drawImage(imprint,0,0,width,height);
    for (const b of branches) {
      const a=animations.get(b.row.name);
      if (!a && b.row.status!=='running') continue;
      paintBranch(layer,b,a?.grow ? 0 : 1,a?.fromBud ?? b.row.buds.length,a?.fromCheck ?? b.checks.length);
    }
  }
  function emit(b,n,back,now) {
    const volume=back ? b.row.tokens.output_tokens : b.row.tokens.input_tokens;
    const density=1+Math.min(5,Math.floor(Math.log10(1+(volume||0))));
    const count=Math.min(12,Math.ceil(Math.log2(1+n))*density,48-particles.length);
    for (let i=0;i<count;i++) particles.push({name:b.row.name,back,start:now+i*90,
      duration:1250-Math.min(500,n*18),offset:(i%3-1)*1.4});
  }
  function update(force=false) {
    if (document.hidden||!onScreen) return;
    const rows=growthRows(state), now=performance.now(), dpr=Math.min(2,window.devicePixelRatio||1);
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if (!w||!h) return;
    const checks=new Map();
    for (const c of [...state.checks].reverse()) {
      if (!checks.has(c.run)) checks.set(c.run,[]);
      checks.get(c.run).push(c);
    }
    const next=JSON.stringify([w,h,dpr,state.hero,
      rows.map(r=>[r.name,r.revision,r.status,r.started,r.checks,r.current_wait?.seconds]),state.checks]);
    if (!force && key===next) {
      if (selectedHit) show(selectedHit);
      return;
    }
    key=next; width=w;height=h;dpi=dpr;
    for (const surface of [canvas,cached,archive,imprint]) {
      if (surface.width!==Math.round(w*dpi)||surface.height!==Math.round(h*dpi)) {
        surface.width=Math.round(w*dpi);surface.height=Math.round(h*dpi);
      }
    }
    layer.setTransform(dpi,0,0,dpi,0,0);
    history.setTransform(dpi,0,0,dpi,0,0);
    permanent.setTransform(dpi,0,0,dpi,0,0);
    const byName=new Map(rows.map(r=>[r.name,r])), built=new Map(), building=new Set();
    function make(r) {
      if (built.has(r.name)) return built.get(r.name);
      building.add(r.name);
      const ancestor=byName.get(r.resumed_from);
      const b=stem(r,ancestor&&!building.has(ancestor.name) ? make(ancestor) : null,w,h);
      b.checks=checks.get(r.name)||[];b.waitStamp=observed;
      b.streamPhase=lookup.get(r.name)?.streamPhase||0;
      built.set(r.name,b);building.delete(r.name);return b;
    }
    branches=rows.map(make);
    for (const b of branches) {
      const r=b.row, old=prior.get(r.name);
      const restarted=old && state.mode==='demo' && Array.isArray(r.revision) && r.revision[0]!==old.revision[0];
      const fresh=(!old||restarted) && (seen||r.seconds<2) && r.status==='running';
      const bud=old&&!restarted ? old.buds.length : fresh ? 0 : r.buds.length;
      const check=old&&!restarted ? old.checks : r.checks;
      const returned=old&&!old.has_report&&r.has_report;
      const arrived=Math.max(0,r.events_seen-(old&&!restarted ? old.events_seen : fresh ? 0 : r.events_seen));
      if (!settling && moving() && (fresh||bud<r.buds.length||check<r.checks||returned)) {
        const prev=restarted ? null : animations.get(r.name);
        animations.set(r.name,{start:now,grow:fresh||Boolean(prev?.grow),grown:fresh ? 0 : prev?.grown||0,
          fromBud:bud,fromCheck:check,reportAt:returned ? now : prev?.reportAt});
      }
      if (!settling && moving() && !r.current_wait && r.status==='running' && (arrived||fresh)) {
        const dispatch=r.buds.slice(bud).some(([k])=>k==='command_execution'||k==='web_search');
        const output=r.buds.some(([k,n,exit],i)=>n>(old?.buds[i]?.[1]||0) ||
          (k==='command_execution'&&exit!=null&&old?.buds[i]?.[2]==null));
        if (fresh || dispatch || r.tokens.input_tokens>(old?.tokens.input_tokens||0)) emit(b,Math.max(1,arrived),false,now);
        if (output || r.tokens.output_tokens>(old?.tokens.output_tokens||0)) emit(b,Math.max(1,arrived),true,now);
      }
    }
    prior=byName;seen=true;
    for (const name of animations.keys()) if (!byName.has(name)) animations.delete(name);
    particles=particles.filter(p=>byName.get(p.name)?.status==='running'&&!byName.get(p.name)?.current_wait);
    const focus=selectedHit, oldGroup=focus&&hits.find(g=>g[0].b===focus.b);
    const item=oldGroup ? Math.max(0,oldGroup.indexOf(focus)) : 0;
    indexScene();
    if (focus) {
      const group=hits.find(g=>g[0].b.row.name===focus.b.row.name);
      show(group?.find(hit=>hit.text===focus.text)||group?.[item]||null);
    }
    bake();wake();
  }
  function returnPoint(b,t) {
    // Measure the return through each ancestor up to its fork.
    const route=[];let end=1,total=0;
    for (let segment=b;segment;segment=segment.parent) {
      const length=end*Math.max(1,segment.points.at(-1).x-segment.points[0].x);
      route.push({segment,end,length});total+=length;end=segment.joint;
    }
    let distance=t*total;
    for (const part of route) {
      if (distance<=part.length) return along(part.segment,part.end*(1-distance/part.length));
      distance-=part.length;
    }
    return along(route.at(-1).segment,0);
  }
  function draw(now) {
    frame=0;if (document.hidden||!onScreen) return;
    const dt=lastT ? Math.min(.06,(now-lastT)/1000) : 0;lastT=now;
    const seconds=snapshotSeconds+(now-observed)/1000;
    if (motionEnabled) {
      pulseTime+=dt;
      flow+=dt*(.037+.26*circulationLoad);
      claudePhase=(claudePhase+dt/breathPeriod(state.activity.last_claude_at,seconds))%1;
      codexPhase=(codexPhase+dt/breathPeriod(state.activity.last_codex_at,seconds))%1;
    }
    ctx.setTransform(dpi,0,0,dpi,0,0);ctx.clearRect(0,0,width,height);
    ctx.globalAlpha=Math.exp(-Math.max(0,seconds-archiveAt)*.55/3600);
    ctx.drawImage(archive,0,0,width,height);ctx.globalAlpha=1;
    ctx.drawImage(cached,0,0,width,height);
    let rebake=false;
    for (const [name,a] of animations) {
      const b=sceneBranch(name);if (!b) continue;
      const age=now-a.start;
      if (a.grow && !b.row.current_wait) a.grown+=dt*1000;
      const progress=spring(a.grown/1100), size=spring(age/540);
      if (a.grow) vein(ctx,b,progress,2.5,hue(b.row.model));
      for (let i=a.fromBud;i<b.budPoints.length;i++) {
        if (!a.grow || b.budPoints[i].position<=progress) sprout(ctx,b.budPoints[i],size,budInk(b.row.buds[i]));
      }
      for (let i=a.fromCheck;i<b.checks.length;i++) sprout(ctx,checkPoint(b,i),size,b.checks[i].exit===0 ? '#d98a6c' : '#ee7c7c');
      if (a.reportAt!=null && now-a.reportAt<1200) {
        const p=returnPoint(b,spring((now-a.reportAt)/1200));
        ctx.shadowBlur=14;ctx.shadowColor=hue(b.row.model);circle(ctx,p.x,p.y,4,'#eef9fc');ctx.shadowBlur=0;
      }
      if (age>=1200 && (!a.grow || progress>=1)) { animations.delete(name);rebake=true; }
    }
    if (rebake) bake();
    particles=particles.filter(p=>{
      const t=(now-p.start)/p.duration;
      if (t<0) return true;
      if (t>=1) return false;
      const b=sceneBranch(p.name);if (!b) return false;
      const xy=p.back ? returnPoint(b,t) : along(b,t);
      circle(ctx,xy.x,xy.y+p.offset,1.5,p.back ? hue(b.row.model) : '#f0b89e');return true;
    });
    function travel(b,position,radius,colour) {
      const growth=animations.get(b.row.name);
      if (growth?.grow) position*=spring(growth.grown/1100);
      const p=along(b,position);circle(ctx,p.x,p.y,radius,colour);
    }
    if (branches.length) {
      const count=6+Math.round(78*circulationLoad);
      for (let i=0;i<count;i++) {
        const distance=flow+i*.414214;
        const route=Math.floor(((i*.618034)%1)*branches.length)+Math.floor(distance);
        travel(branches[route%branches.length],distance%1,1.55,'#b1c7baaa');
      }
    }
    // Budget across concurrent runs as well as within each stream.
    const budget=Math.max(1,Math.floor(200/Math.max(1,liveRates.size)));
    let remaining=200;
    for (const r of liveRates.values()) {
      const b=sceneBranch(r.name),rate=r.event_bytes_per_second;
      if (!b || !rate || !remaining) continue;
      const intensity=rate/(rate+2048), count=Math.min(remaining,budget,1+Math.round(20*intensity));
      remaining-=count;
      if (motionEnabled) b.streamPhase=(b.streamPhase+dt*(.14+.9*intensity))%1;
      for (let i=0;i<count;i++) travel(b,(b.streamPhase+i/count)%1,2,hue(r.model));
    }
    orb(ctx,cellBox(width,height,false),claudePhase,'#d98a6c',0);
    orb(ctx,cellBox(width,height,true),codexPhase,currentHero?.model ? hue(currentHero.model) : '#8baeb8',thinking ? pulseTime*.85 : 0);
    for (const b of waiting) {
      const w=b.row.current_wait, left=Math.ceil(w.remaining-(now-b.waitStamp)/1000*w.rate);
      if (left<=0) continue;
      const p=along(b,.87), radius=3+2*clamp01(left/w.seconds);
      ctx.beginPath();const dormant=along(b,.76);ctx.moveTo(dormant.x,dormant.y);
      for (let i=37;i<=41;i++) ctx.lineTo(b.points[i].x,b.points[i].y);
      ctx.lineTo(p.x,p.y);ctx.lineWidth=2;ctx.strokeStyle='#a38d63';ctx.stroke();
      circle(ctx,p.x,p.y,radius+4,'#e7c46e24');circle(ctx,p.x,p.y,radius,'#e7c46e');
      ctx.fillStyle='#eed290';ctx.font='12px Consolas, monospace';ctx.fillText(left+' s',p.x-10,p.y-12);
    }
    if (selectedHit) {
      ctx.strokeStyle='#e8e8ea';ctx.lineWidth=1;ctx.beginPath();ctx.arc(selectedHit.x,selectedHit.y,8,0,tau);ctx.stroke();
    }
    if (moving()) frame=requestAnimationFrame(draw);
    else if (waiting.some(b=>b.row.current_wait.remaining>(now-b.waitStamp)/1000*b.row.current_wait.rate)) {
      clearTimeout(timer);timer=setTimeout(wake,1000);
    }
  }
  let lookup=new Map(),waiting=[];
  function sceneBranch(name) { return lookup.get(name); }
  function wake() {
    lookup=new Map(branches.map(b=>[b.row.name,b]));
    waiting=branches.filter(b=>b.row.current_wait);
    if (!frame && !document.hidden && onScreen) frame=requestAnimationFrame(draw);
  }
  function show(hit) {
    selectedHit=hit;info.hidden=!hit;
    if (hit) {
      const live=liveRates.get(hit.b.row.name);
      put(info,hit.text+' · circulation '+compact(circulatingTokens)+' tokens in the last hour'+
        (live ? ' · log growth '+num(live.event_bytes_per_second)+' bytes/s' : ''));
    }
    if (!moving()&&!frame&&!document.hidden&&onScreen) frame=requestAnimationFrame(draw);
  }
  canvas.onpointermove=e=>{
    const rect=canvas.getBoundingClientRect(),x=e.clientX-rect.left,y=e.clientY-rect.top;
    const col=Math.floor(x/20),row=Math.floor(y/20);let closest=null,min=100;
    for (let i=col-1;i<=col+1;i++) for (let j=row-1;j<=row+1;j++) {
      for (const hit of bins.get(i+','+j)||[]) {
        const d=(hit.x-x)**2+(hit.y-y)**2;if (d<=min) { closest=hit;min=d; }
      }
    }
    show(closest);
  };
  canvas.onpointerleave=()=>show(null);
  canvas.onclick=()=>{ if (selectedHit) selectRun(selectedHit.b.row.name); };
  canvas.onfocus=()=>show(selectedHit||hits.find(g=>g[0].b.row.name===state.hero)?.[0]||hits[0]?.[0]);
  canvas.onblur=()=>show(null);
  canvas.onkeydown=e=>{
    if (!hits.length) return;
    if (e.key==='Enter') {canvas.onclick();return;}
    if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    let i=Math.max(0,hits.findIndex(g=>g[0].b===selectedHit?.b)),j=Math.max(0,hits[i].indexOf(selectedHit));
    if (e.key==='ArrowLeft'||e.key==='ArrowRight') {i=(i+hits.length+(e.key==='ArrowLeft'?-1:1))%hits.length;j=0;}
    else j=(j+hits[i].length+(e.key==='ArrowUp'?-1:1))%hits[i].length;
    show(hits[i][j]);
  };
  function reset() {
    clearTimeout(timer);cancelAnimationFrame(frame);frame=0;lastT=0;particles=[];animations.clear();
    if (document.hidden||!onScreen) return;
    settling=true;update(true);settling=false;
  }
  document.addEventListener('visibilitychange',reset);document.addEventListener('motionchange',reset);
  new ResizeObserver(()=>update(true)).observe(canvas);
  new IntersectionObserver(([entry])=>{
    if (onScreen!==entry.isIntersecting) {onScreen=entry.isIntersecting;reset();}
  }).observe(canvas);
  return update;
}
let growthView;
function updateGrowth() {
  if (!growthView) growthView=makeGrowth($('growth'));
  growthView();
}
