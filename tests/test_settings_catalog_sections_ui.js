const assert=require('assert'),fs=require('fs'),vm=require('vm');
const names=['business','algorithm','turnover','locations','owners','layout'];
const buttons=names.map(section=>({dataset:{section},setAttribute(key,value){this[key]=value;}}));
const panels=new Map(names.map(name=>[name+'-settings',{hidden:name!=='business',querySelector(){return this.frame||null;}}]));
vm.runInNewContext(fs.readFileSync('apps/static/settings-sections.js','utf8'),{
  document:{querySelectorAll:()=>buttons,getElementById:id=>panels.get(id)}
});
for(const button of buttons){
  button.onclick();
  for(const name of names)assert.equal(panels.get(name+'-settings').hidden,name!==button.dataset.section);
  assert.equal(button['aria-pressed'],'true');
}
const html=fs.readFileSync('apps/static/settings.html','utf8');
for(const name of names)assert(html.includes(`data-section="${name}"`));
assert.equal((html.match(/<iframe/g)||[]).length,1); // 仅布局导入的预览，校验通过后才加载
assert(!/<iframe[^>]*src=/.test(html));
assert(html.includes('id="locations-rows"'));
assert(html.includes('id="owners-rows"'));
assert(html.includes('data-prefix="locations-"'));
assert(html.includes('data-prefix="owners-"'));
assert(!html.includes('id="locations-project"'));
assert(!html.includes('id="owners-project"'));
assert.equal((html.match(/<nav>/g)||[]).length,1);
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(match=>match[1]);
assert.equal(ids.length,new Set(ids).size);
for(const file of ['slotting.html','picking-path.html']){
  const page=fs.readFileSync('apps/static/'+file,'utf8');
  assert(!page.includes('href="/whshelve/owners"'));
  assert(!page.includes('href="/whshelve/locations"'));
}
console.log('Settings catalog section UI checks passed');
