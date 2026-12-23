// 其他仓库的布局：米制绘图坐标、自有编号格式、超过5层。
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const THREE={...require('../apps/static/vendor/three.min.js')};
const nodes=[['STAGING',5,-3],['F',5,0],['A:0',0,0],['A:1',0,1],['A:9',0,9],['B:0',10,0],['B:1',10,1],['B:9',10,9]].map(([id,x,y])=>({id,x,y}));
const aisles=[['STAGING','F'],['A:0','F'],['F','B:0'],['A:0','A:1'],['A:1','A:9'],['B:0','B:1'],['B:1','B:9'],['A:9','B:9']].map(([from,to],i)=>({id:'L'+i,from,to,direction:'both'}));
const slots=[],objects=[];
for(const [rack,node,x] of [['C1','A',2],['C2','B',8]])for(const column of [1,9])for(let level=1;level<=7;level++){
  const slot_id=rack+'-'+column+'-'+level;
  slots.push({slot_id,location_code:`WZ-B2-${rack.slice(1)}-${column}-${level}`,rack,column,level,node:node+':'+column});
  objects.push({type:'box',slot_id,size:{width:1,height:1,depth:1},position:{x,y:column,z:level*1.5},color:1,opacity:.2});
}
const layout={schema_version:1,warehouse_type:'rack',nodes,aisles,ports:[{id:'IN',type:'inbound',node:'STAGING'}],default_ports:{inbound:'IN'},slots,
  visualization:{unit:'m',config:{origin:{x:0,y:0,z:0}},objects}};
const elements=new Map();
class Element {
  constructor(){this.children=[];this.value='5';this.style={};this.clientWidth=1000;this.clientHeight=500;this.textContent='';}
  append(...items){for(const item of items){item.parentElement=this;this.children.push(item);}}
  appendChild(item){this.append(item);}
  replaceChildren(){this.children=[];}
  remove(){this.parentElement.children=this.parentElement.children.filter(c=>c!==this);}
  setAttribute(){}
  addEventListener(){}
  getBoundingClientRect(){return {left:0,top:0,width:1000,height:500};}
  getContext(){return {measureText:text=>({width:text.length*48}),fillText(){}};}
}
const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
el('canvas').parentElement=new Element();
el('warehouse-layout').textContent=JSON.stringify(layout);
let scene;
THREE.WebGLRenderer=class{constructor(){this.domElement=new Element();}setPixelRatio(){}setSize(){}render(s){scene=s;}};
THREE.OrbitControls=class{constructor(){this.target=new THREE.Vector3();}dispose(){}addEventListener(){}update(){}};
const context={THREE,document:{getElementById:el,createElement:()=>new Element(),createElementNS:()=>new Element(),documentElement:{classList:{contains:()=>true}},addEventListener(){}},
  window:{},devicePixelRatio:1,ResizeObserver:class{observe(){}},requestAnimationFrame(){}};
vm.runInNewContext(fs.readFileSync('apps/static/warehouse-preview.js','utf8'),context);
assert.equal(el('error').textContent,'');
const preview=context.window.warehousePreview,plain=value=>JSON.parse(JSON.stringify(value));
assert.deepEqual(plain(preview.racks()),['C1','C2']);
assert.deepEqual(plain(preview.config.origin),{x:5,y:-3,z:0},'起点取自默认入口');
assert.deepEqual(plain(preview.mapPoint({x:10,y:9})),{x:10,y:9},'米制布局不再换算');
assert(scene.children.filter(m=>m.userData.level===7).every(m=>m.visible),'“全部层”须显示5层以上的货位');
const show=points=>preview.setData({targets:['C1-9-7'],mode:'outbound',paths:[points.map(([x,y])=>({x,y}))]});
show([[5,-3],[5,0],[0,0],[0,9],[10,9],[10,1]]);
assert.throws(()=>show([[0,5],[10,5]]),/穿过货架/,'巷道之间没有横通道');
assert.throws(()=>show([[0,0],[0,12]]),/穿过货架/,'超出巷道终点');
assert.throws(()=>show([[0,0],[10,9]]),/正交/);
const buttons=el('canvas').parentElement.children.filter(e=>e.className==='target-marker');
assert.equal(buttons[0].title,'WZ-B2-1-9-7');
el('slotId').value='wz-b2-2-9-6';el('locate').onclick();
assert(el('detail').textContent.startsWith('WZ-B2-2-9-6'));
el('slotId').value='01406-03-C-14-01-001';el('locate').onclick();
assert.equal(el('detail').textContent,'货位不存在。');
for(const mode of ['inbound','outbound']){el('mode').value=mode;el('mode').onchange();}
el('originX').valueAsNumber=0;el('originY').valueAsNumber=5;el('applyOrigin').onclick();
assert.deepEqual(plain(preview.config.origin),{x:0,y:5,z:0});
el('originX').valueAsNumber=4;el('applyOrigin').onclick();
assert.equal(el('detail').textContent,'起点须在通道上。');
console.log('Metric layout, custom location codes and network path checks passed');
