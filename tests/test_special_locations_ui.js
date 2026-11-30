const assert=require('assert'),fs=require('fs'),vm=require('vm');
const elements=new Map();
const element=()=>({children:[],value:'',textContent:'',replaceChildren(...items){this.children=items;},append(...items){this.children.push(...items);}});
const get=id=>{if(!elements.has(id))elements.set(id,element());return elements.get(id);};
const data=JSON.parse(fs.readFileSync('config/location_catalog.json','utf8'));
vm.runInNewContext(fs.readFileSync('apps/static/locations.js','utf8'),{
  document:{getElementById:get,createElement:element},
  Option:function(label,value){this.textContent=label;this.value=value;},
  fetch:async()=>({ok:true,json:async()=>data})
});
setImmediate(()=>{
  try{
    assert.equal(get('rows').children.length,659);
    const rows=()=>get('rows').children.map(tr=>tr.children.map(td=>td.textContent));
    assert(rows().some(r=>r[1]==='E001'&&r[4]==='临时货位'&&r[5]==='正常货位不足时补足'));
    assert(rows().some(r=>r[1]==='WH0302djhw'&&r[4]==='不动货位'&&r[5]==='禁止出库'));
    get('project').value='老窖城配项目';get('project').onchange();
    assert.equal(get('rows').children.length,440);
    assert(rows().some(r=>r[1]==='E001'));
    console.log('PASS: special locations remain visible with their stock and outbound rules.');
  }catch(error){console.error(error);process.exitCode=1;}
});
