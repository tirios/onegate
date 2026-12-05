// Run from the project root with node tests/test_findings.cjs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  children = [];
  attributes = {};
  setAttribute(key,value) { this.attributes[key] = value; }
  getAttribute(key) { return this.attributes[key]; }
  classList = {toggle: (name,on) => { this.className = on ? name : ''; }};
  append(child) { this.children.push(child); }
  child() {
    const child = new Element();
    this.append(child);
    return child;
  }
  createTHead() { return this.child(); }
  createTBody() { return this.child(); }
  insertRow() { return this.child(); }
  insertCell() { return this.child(); }
}

const page = vm.createContext({
  document: {createElement: () => new Element(), querySelectorAll: () => [],
    getElementById: () => new Element(), documentElement:new Element(), addEventListener() {}},
  EventSource: class { addEventListener() {} },
  setInterval() {}
});
vm.runInContext(fs.readFileSync('static/app.js', 'utf8'), page);
for (const [rows, columns] of [[200, 12], [201, 12], [200, 13], [201, 13]]) {
  const finding = Object.fromEntries(Array.from({length: columns}, (_, i) => ['key' + i, i]));
  const report = page.report(JSON.stringify({findings: Array(rows).fill(finding), notes: 'retained'}));
  const [head, body] = report.children[0].children[0].children;
  assert.equal(head.children[0].children.length, 12);
  assert.equal(body.children.length, 200);
  assert.ok(body.children.every(row => row.children.length === 12));
  const note = report.children.find(n => n.className === 'notice');
  assert.equal(Boolean(note), rows > 200 || columns > 12);
  assert.match(report.children.at(-1).textContent, /retained/);
}
console.log('Findings table bounds and truncation notices passed.');
const finding = {title:'Example',severity:'high',scenario:'<b>plain text</b>'};
const output = page.report(JSON.stringify([finding]));
const row = output.children[0].children[0].children[1].children[0];
assert.equal(row.className,'finding-folded');
assert.equal(row.children[1].children.at(-1).textContent,'high');
assert.equal(row.children[2].children.at(-1).textContent,finding.scenario);
const toggle = row.children[0].children.at(-1);
toggle.onclick();
assert.equal(toggle.getAttribute('aria-expanded'),'true');
assert.equal(row.className,'');
console.log('Severity cards expand and retain plain-text fields.');
