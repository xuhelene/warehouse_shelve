const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
(async () => {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {value:'',files:[],replaceChildren(...children){this.children=children;}});
    return elements.get(id);
  };
  const rows = [
    {warehouse_code:'WH01',project_name:'老窖',project_code:'P',code:'WHCP01',name:'正式名称',aliases:['城配-国窖'],sku_id:'0001',sku_name:'商品一'},
    {warehouse_code:'WH01',project_name:'泸州',project_code:'Q',code:'LZJC',name:'泸州货主',aliases:[],sku_id:'0002',sku_name:'商品二'},
  ];
  const calls=[];
  vm.runInNewContext(fs.readFileSync('apps/static/owners.js','utf8'), {
    document:{getElementById:get,createElement:()=>({children:[],append(child){this.children.push(child);}})},
    Option:function(text,value){return {text,value};},
    FormData:class{append(){}},
    fetch:async (url,options)=>{calls.push([url,options]);return {ok:true,json:async()=>({rows})};},
  });
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(get('rows').children.length,2);
  get('search').value='城配-国窖';get('search').oninput();
  assert.equal(get('rows').children.length,1);
  assert.equal(get('rows').children[0].children[3].textContent,'WHCP01');
  assert.equal(get('rows').children[0].children[6].textContent,'0001');
  get('search').value='';get('project').value='泸州';get('project').onchange();
  assert.equal(get('rows').children.length,1);
  assert.equal(get('rows').children[0].children[3].textContent,'LZJC');
  get('file').files=[{}];await get('file').onchange();
  assert.equal(calls[1][1].method,'POST');
  assert.equal(get('file').disabled,false);
  assert(get('status').textContent.includes('已保存'));
  console.log('Owner catalog UI checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
