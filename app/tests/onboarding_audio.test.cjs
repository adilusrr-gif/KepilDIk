const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function screen() {
  const nodes = new Map();
  function element() {return {hidden:false, textContent:'', children:[], style:{setProperty(){}}, attributes:{},
    append(child){this.children.push(child);},setAttribute(k,v){this.attributes[k]=v;},
    getAttribute(k){return this.attributes[k];},removeAttribute(k){delete this.attributes[k];},
    elements:{login:{focus(){}}}};}
  const node = id => {if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);};
  const document = {hidden:false,getElementById:node,createElement:element,addEventListener(){}};
  const clips=[];
  class Audio {
    constructor(src){this.src=src;this.stopped=false;clips.push(this);}
    play(){return Promise.resolve();} pause(){this.stopped=true;}
    removeAttribute(){} load(){}
  }
  let source=fs.readFileSync(path.join(__dirname,'../web/auth.js'),'utf8');
  source=source.slice(0,source.indexOf('  let register = false;'))+'})();';
  vm.runInNewContext(source,{document,Audio,window:{addEventListener(){}},location:{pathname:'/'},
    matchMedia:()=>({matches:false}),setTimeout:()=>1,clearTimeout(){}});
  return {node,clips,document};
}
test('all five recordings advance only when speech ends, and stop on last',()=>{
  const {node,clips}=screen();node('intro-speak').onclick();
  for(let i=0;i<5;i++) {
    assert.equal(node('intro-count').textContent,`${i+1} / 5`);
    assert.equal(clips.length,i+1);assert.equal(clips[i].src,`/audio/intro-${i+1}.mp3`);
    clips[i].onended();assert.equal(clips[i].stopped,true);
  }
  assert.equal(clips.length,5);assert.equal(node('intro-count').textContent,'5 / 5');
  assert.equal(node('intro-speak').getAttribute('aria-pressed'),'false');
});
for(const action of ['stop','manual','pause','hidden','error']) {
  test(`${action} prevents continuation; replay starts selected card`,()=>{
    const {node,clips,document}=screen();node('intro-speak').onclick();const first=clips[0];
    if(action==='stop')node('intro-speak').onclick();
    if(action==='manual')node('intro-next').onclick();
    if(action==='pause')node('intro-pause').onclick();
    if(action==='hidden')document.hidden=true;
    if(action==='error')first.onerror();
    first.onended();assert.equal(clips.length,1);assert.equal(first.stopped,true);
    if(action==='error')assert.match(node('intro-audio-status').textContent,/Не удалось/);
    document.hidden=false;node('intro-speak').onclick();assert.equal(clips.length,2);
    assert.equal(clips[1].src,`/audio/intro-${action==='manual'?2:1}.mp3`);
    first.onended();assert.equal(clips.length,2);
  });
}
