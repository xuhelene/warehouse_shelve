const assert=require('assert'),fs=require('fs'),vm=require('vm');
(async()=>{
  const elements=new Map();
  const make=()=>({value:'',children:[],replaceChildren(...children){this.children=children;},append(child){this.children.push(child);}});
  const get=id=>{
    assert(!['locations-project','owners-project'].includes(id),'tab 内不应再依赖项目选择框');
    if(!elements.has(id))elements.set(id,make());return elements.get(id);
  };
  const document={getElementById:get,createElement:make};
  let ready;
  const settingsContext={scope:{warehouse_code:'WH',project_code:'12'},projectName:'项目',query:()=>'?warehouse_code=WH',ready:new Promise(resolve=>{ready=resolve;})};
  const listeners=[];
  const window={settingsContext,addEventListener(type,fn){assert.equal(type,'settings-scope-changed');listeners.push(fn);}};
  const scopes=[['WH','项目'],['WH','其他项目'],['WH2','项目']];
  const context=vm.createContext({document,window,fetch:async url=>({ok:true,json:async()=>url.includes('/locations?')?
    {rows:scopes.map(([warehouse_code,project_name],i)=>({warehouse_code,location_code:'S'+i,project_name,project_code:''})),
      special_locations:['WH','WH2'].map(warehouse_code=>({warehouse_code,location_code:'E001',project_name:''}))}:
    {rows:scopes.map(([warehouse_code,project_name],i)=>({warehouse_code,project_name,project_code:'原始编码',code:'O'+i,name:'货主',aliases:['别名'],sku_id:'0001',sku_name:'货品'}))}})});
  for(const kind of ['locations','owners']){
    document.currentScript={dataset:{prefix:kind+'-'}};
    vm.runInContext(fs.readFileSync('apps/static/'+kind+'.js','utf8'),context);
  }
  assert.equal(get('locations-rows').children.length,0,'等待顶部选择初始化');
  ready();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(get('locations-rows').children.length,2);
  assert.equal(get('locations-rows').children[0].children[1].textContent,'S0');
  assert.equal(get('owners-rows').children.length,1);
  get('owners-search').value='不存在';get('owners-search').oninput();
  assert.equal(get('owners-rows').children.length,0);
  assert.equal(get('locations-rows').children.length,2);
  assert(get('owners-status').textContent.includes('当前显示 0 个货主'));
  get('owners-search').value='';
  settingsContext.projectName='其他项目';settingsContext.scope.project_code='其他项目';listeners.forEach(fn=>fn());
  assert.equal(get('locations-rows').children.length,2);
  assert.equal(get('locations-rows').children[0].children[1].textContent,'S1');
  assert.equal(get('locations-rows').children[1].children[1].textContent,'E001');
  assert.equal(get('owners-rows').children.length,1);
  assert.equal(get('owners-rows').children[0].children[3].textContent,'O1');
  settingsContext.scope.warehouse_code='WH2';settingsContext.projectName='项目';listeners.forEach(fn=>fn());
  assert.equal(get('locations-rows').children.length,0,'切换仓库后不再显示原仓库货位');
  assert.equal(get('owners-rows').children.length,0,'切换仓库后不再显示原仓库货主');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(get('locations-rows').children.length,2);
  assert.equal(get('locations-rows').children[0].children[1].textContent,'S2');
  assert.equal(get('owners-rows').children[0].children[3].textContent,'O2');
  settingsContext.projectName='空项目';listeners.forEach(fn=>fn());
  assert.equal(get('locations-rows').children.length,1,'保留当前仓库公共货位');
  assert.equal(get('owners-rows').children.length,0);
  console.log('Settings catalogs share the page without control conflicts');
})().catch(error=>{console.error(error);process.exitCode=1;});
