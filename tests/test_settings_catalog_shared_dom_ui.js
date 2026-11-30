const assert=require('assert'),fs=require('fs'),vm=require('vm');
(async()=>{
  const elements=new Map();
  const make=()=>({value:'',children:[],replaceChildren(...children){this.children=children;},append(child){this.children.push(child);}});
  const get=id=>{if(!elements.has(id))elements.set(id,make());return elements.get(id);};
  const document={getElementById:get,createElement:make};
  const context=vm.createContext({document,Option:function(text,value){return {text,value};},fetch:async url=>({ok:true,json:async()=>url.endsWith('locations')?
    {rows:[{warehouse_code:'WH',location_code:'S',project_name:'项目',project_code:'P'}]}:
    {rows:[{warehouse_code:'WH',project_name:'项目',project_code:'P',code:'O',name:'货主',aliases:['别名'],sku_id:'0001',sku_name:'货品'}]}})});
  for(const kind of ['locations','owners']){
    document.currentScript={dataset:{prefix:kind+'-'}};
    vm.runInContext(fs.readFileSync('apps/static/'+kind+'.js','utf8'),context);
  }
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(get('locations-rows').children.length,1);
  assert.equal(get('owners-rows').children.length,1);
  get('owners-search').value='不存在';get('owners-search').oninput();
  assert.equal(get('owners-rows').children.length,0);
  assert.equal(get('locations-rows').children.length,1);
  get('locations-project').value='其他项目';get('locations-project').onchange();
  assert.equal(get('locations-rows').children.length,0);
  assert(get('owners-status').textContent.includes('当前显示 0 个货主'));
  console.log('Settings catalogs share the page without control conflicts');
})().catch(error=>{console.error(error);process.exitCode=1;});
