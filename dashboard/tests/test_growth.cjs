// Exercise the scene independently of a browser's paint and layout engines.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

const frames=new Map(), listeners={}, info={};
let frameId=0, now=1000, selection;
function surface() {
  const stats={};
  const drawing=new Proxy({}, {get:(_,name)=>(...args)=>{
    assert.ok(args.every(x=>typeof x!=='number'||Number.isFinite(x)));
    stats[name]=(stats[name]||0)+1;
    if (name==='createRadialGradient') return {addColorStop(){}};
  }});
  return {width:0,height:0,clientWidth:1280,clientHeight:245,getContext:()=>drawing,stats};
}
const canvas=surface();
const context=vm.createContext({
  document:{hidden:false,createElement:surface,addEventListener:(k,fn)=>listeners[k]=fn},
  window:{devicePixelRatio:1},performance:{now:()=>now},motionEnabled:true,
  snapshotSeconds:Date.parse('2026-11-25T13:00:00')/1000,thinking:false,liveRates:new Map(),
  circulatingTokens:0,circulationLoad:0,compact:String,
  ResizeObserver:class{observe(){}},IntersectionObserver:class{observe(){}},
  setTimeout,clearTimeout,requestAnimationFrame:fn=>{frames.set(++frameId,fn);return frameId;},
  cancelAnimationFrame:id=>frames.delete(id),$:id=>id==='growth'?canvas:info,
  put:(node,text)=>{node.textContent=text;},modelName:r=>r.model,hue:()=>'#6cc4d9',
  totalTokens:r=>r.tokens.input_tokens,num:String,checksResult:()=>'Passed',selectRun:name=>selection=name
});
vm.runInContext(fs.readFileSync('static/growth.js','utf8'),context);
function run(i) {
  return {name:'sample-'+i,tag:'Sample '+i,started:'2026-11-25T12:00:00',ended:'2026-11-25T12:01:00',
    seconds:60,model:'sol',status:'ok',tokens:{input_tokens:500,output_tokens:12},has_brief:true,has_report:true,
    checks:0,wait_marks:[],waits:0,buds:[['command_execution',120,0],['file_change',2,null]],
    events_seen:6,revision:1};
}
const all=Array.from({length:200},(_,i)=>run(i));
const child=all.at(-1), parent=all[0];child.resumed_from=parent.name;
const ancestor=context.stem(parent,null,1280,245), continuation=context.stem(child,ancestor,1280,245);
assert.deepEqual(continuation.points[0],context.along(ancestor,continuation.joint));
context.state={day:'2026-11-25',now:'2026-11-25T13:00:00',runs:all,checks:[],live:[],hero:child.name,activity:{}};
context.currentHero=child;context.observed=now;
function frame() {
  now+=17;const ready=[...frames.values()];frames.clear();for(const fn of ready)fn(now);
}
context.updateGrowth();frame();
assert.equal(context.growthRows(context.state).length,200);
const before=canvas.stats.drawImage;
for(let i=0;i<60;i++)frame();
assert.equal(canvas.stats.drawImage-before,120); // Ageing highlight and permanent history are both cached.
assert.equal(canvas.stats.quadraticCurveTo||0,0);
assert.ok(canvas.stats.arc>0); // Resting orbs and floor circulation still move.
const restingArcs=canvas.stats.arc;
context.circulationLoad=1;frame();
assert.ok(canvas.stats.arc-restingArcs>restingArcs/61);
assert.ok(canvas.stats.arc-restingArcs<100);
assert.equal(context.breathPeriod(null,0),context.breathPeriod(0,1800));
assert.ok(context.breathPeriod(0,0)<context.breathPeriod(0,900));
assert.equal(context.cellBox(1280,245,false).rx,context.cellBox(1280,245,false).ry);
canvas.onfocus();assert.match(info.textContent,/199/);
canvas.onkeydown({key:'ArrowDown',preventDefault(){}});
assert.match(info.textContent,/step 1.*120 characters.*exit 0/);
canvas.onkeydown({key:'Enter'});assert.equal(selection,child.name);canvas.onblur();

const active={...run(201),status:'running',ended:null,has_report:false,seconds:0,buds:[],events_seen:1};
context.state.runs=[active,...all];context.state.hero=active.name;context.currentHero=active;
context.state.live=[active.name];context.updateGrowth();frame();
assert.ok(canvas.stats.arc>0);
const rates=all.map(r=>({...r,status:'running',event_bytes_per_second:4096}));
context.state.runs=rates;context.state.live=rates.map(r=>r.name);
context.liveRates=new Map(rates.map(r=>[r.name,r]));
context.updateGrowth();const busy=canvas.stats.arc;frame();
assert.ok(canvas.stats.arc-busy<=300); // Aggregate stream budget holds even across parallel runs.
context.document.hidden=true;listeners.visibilitychange();assert.equal(frames.size,0);
context.motionEnabled=false;context.document.hidden=false;listeners.visibilitychange();frame();
assert.equal(frames.size,0);
console.log('Forks, cached history, circulation, breathing, inspection, tab pause and motion switch passed.');
