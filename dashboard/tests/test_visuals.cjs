const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  children = [];
  attributes = {};
  dataset = {};
  style = {setProperty(k,v) { this[k]=v; }};
  classList = {toggle() {}};
  setAttribute(k,v) { this.attributes[k]=v; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; }
  querySelector(selector) {
    for (const child of this.children) {
      if (!(child instanceof Element)) continue;
      if (child.className?.split(' ').includes(selector.slice(1))) return child;
      const match=child.querySelector(selector);
      if (match) return match;
    }
  }
}
const stored=new Map();
function page() {
  const nodes=new Map();
  const document={
    documentElement:new Element(),createElement:()=>new Element(),createElementNS:()=>new Element(),
    getElementById(id) { if (!nodes.has(id)) nodes.set(id,new Element()); return nodes.get(id); },
    querySelectorAll:()=>[],addEventListener(){},dispatchEvent(){},getAnimations:()=>[]
  };
  const context=vm.createContext({document,Event,performance,
    localStorage:{getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)},
    EventSource:class {addEventListener(){}},setInterval(){}});
  for (const name of ['usage','growth','app']) vm.runInContext(fs.readFileSync('static/'+name+'.js','utf8'),context);
  return context;
}
const context=page();
const motion=context.document.getElementById('motion');
assert.equal(motion.attributes['aria-pressed'],'true');
motion.onclick();
assert.equal(page().document.getElementById('motion').attributes['aria-pressed'],'false');
motion.onclick();

vm.runInContext('state={activity:{token_samples:[[9000,10000]]}}; liveRates.set("live",{event_bytes_per_second:0});',context);
const signal=(time)=>vm.runInContext('updateSignals('+time+',0); [circulatingTokens,circulationLoad,thinking]',context);
const fresh=signal(9000), older=signal(10800), expired=signal(12600);
assert.equal(fresh[0],older[0]); assert.ok(older[1]<fresh[1]); assert.equal(expired[0],0);
assert.equal(fresh[2],true);
vm.runInContext('liveRates.get("live").current_wait={remaining:2,rate:1}',context);
assert.equal(signal(9000)[2],false);
assert.equal(context.resetCountdown('1970-01-02T00:00:01Z',0),'Resets in 1d 00:00:01');

function widths(parts) {
  const values=parts.children.map(node=>Number(node.style.flexGrow));
  return values.map(value=>100*value/values.reduce((a,b)=>a+b,0));
}
function segments(counts) { return context.stackedBar('Effort',context.effortParts(counts)); }
assert.deepEqual(widths(segments({high:5})),[100]);
const mix=segments({ultra:1,low:1,high:3,unrecorded:5});
assert.deepEqual(widths(mix),[10,30,10,50]);
assert.equal(widths(mix).reduce((a,b)=>a+b,0),100);
assert.match(mix.children[0].title,/low · 1 of 10/);
assert.deepEqual(widths(segments({})),[]);
assert.deepEqual(widths(context.tokenSplit(30,10)),[75,25]);
assert.equal(context.shareMeter('Reasoning',2,8).children[0].style.width,'25%');
const card=context.modelCard('sol',{runs:4,tokens_in:30,tokens_out:10,cache_hit_rate:.5,cached:15,
  success_rate:.75,succeeded:3,finished:4,reasoning:2,median_seconds:15,waits:2,longest_wait:12,effort:{low:4}},null,60);
const gauges=card.querySelector('.model-rates').children;
assert.equal(gauges[1].children[0].children.at(-1).textContent,'75%');
assert.equal(gauges[2].children[0].children[2].attributes['stroke-dasharray'],'25 100');
assert.equal(card.querySelector('.wait-pips').children.length,2);
assert.match(card.querySelector('.model-waits').title,/longest 12 s/);
assert.deepEqual(widths(card.querySelector('.effort-mix').children[1]),[100]);

const run=(time,seconds,ended)=>({started:'2026-11-25T'+time,seconds,ended});
const fit=(rows,whole=false)=>Array.from(context.axisFit(rows,whole));
assert.deepEqual(fit([run('09:30:00',0),run('10:00:00',300)]),[33000,37500]);
assert.deepEqual(fit([run('00:01:00',5)]),[0,1265]);
assert.deepEqual(fit([run('23:50:00',1200,'2026-11-26T00:10:00')]),[84600,86400]);
assert.deepEqual(fit([run('09:30:00',60)],true),[0,86400]);
assert.deepEqual(fit([]),[0,86400]);
console.log('Stat graphics, exact hover values, motion preference and fitted axes passed.');
