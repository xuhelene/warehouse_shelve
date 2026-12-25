const assert=require('assert'),fs=require('fs'),vm=require('vm');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  const elements=new Map(),pending=[],layouts=[];
  const get=id=>{if(!elements.has(id))elements.set(id,{value:'',hidden:true,disabled:false,files:[],addEventListener(k,f){this[k]=f;}});return elements.get(id);};
  get('relocation-mode').value='deep';get('deep-time-limit').value='2';
  get('deep-backend').value='ortools';get('deep-threads').value='3';
  get('layout').contentWindow={warehousePreview:{setData:d=>layouts.push(d),setProjectSlots(){}}};
  vm.runInNewContext(fs.readFileSync('apps/static/relocation.js','utf8'),{
    document:{getElementById:get},window:{warehouseConfigScope:{org_code:'12',warehouse_code:'WH01',project_code:'12',project_codes:{'项目':'12'}},addEventListener(){}},
    URLSearchParams,FormData:class{append(){}},fetch:(url,options)=>new Promise(resolve=>pending.push({url,options,resolve}))
  });
  assert.equal(get('max-columns').disabled,true);assert.equal(get('max-tasks').disabled,true);
  assert.equal(get('deep-workload').hidden,false);assert.equal(get('settings-link').hidden,true);
  pending[0].resolve({ok:true,json:async()=>({rows:[]})});await flush();
  get('inventory-file').onchange({target:{files:[{}]}});
  const row={sku_id:'A',name:'A',slot_id:'H',warehouse_code:'WH01',project_name:'项目',base_quantity:'3',base_unit:'箱'};
  pending[1].resolve({ok:true,json:async()=>({filename:'test.xlsx',warehouse:{org_code:'12',warehouse_code:'WH01'},rows:[row]})});await flush();
  const submit=get('plan-form').onsubmit({preventDefault(){}});await flush();
  assert(pending[2].url.endsWith('/deep/plan'));
  const payload=JSON.parse(pending[2].options.body);
  assert.equal(payload.options.time_limit_s,2);assert.equal(payload.options.max_tasks,undefined);
  assert.equal(payload.options.backend,'ortools');assert.equal(payload.options.threads,3);
  assert.equal(get('deep-threads').disabled,false);
  pending[2].resolve({ok:true,json:async()=>({status:'feasible',mode:'deep',message:'已下移',run_id:'a'.repeat(32),
    tasks:[{source_slot:'H',source_slots:['H'],floor_slot:'F',destination_slot:'F',details:[row]}],remaining_inventory:[{...row,slot_id:'F'}]})});await submit;
  assert.deepEqual(Array.from(layouts.at(-1).clearingSlots),['H']);
  assert.equal(layouts.at(-1).relocationTasks[0].freed_slot,'H');
  const view=new Map(),node=()=>({children:[],style:{},append(n){this.children.push(n);}});
  const element=id=>{if(!view.has(id))view.set(id,node());return view.get(id);};
  vm.runInNewContext(fs.readFileSync('apps/static/relocation-result.js','utf8'),{
    document:{getElementById:element,createElement:node},location:{pathname:'/relocation-results/a'},
    fetch:async()=>({ok:true,json:async()=>({mode:'deep',algorithm:'OR-Tools CP-SAT',status:'feasible',project_name:'项目',message:'建议',warnings:[],skipped:[],
      summary:{down_count:0,occupied_before:2,occupied_after:1},tasks:[{task_no:1,returns_full_pallet:true,source_locations:['高层原位'],
      floor_location:'一层',destination_location:'高层原位',final_layers:2,append_layers:2,max_layers:2,manual_boxes:4,aisle_pallets:2,
      flows:[{source_location:'高层原位',destination_location:'一层'},{source_location:'一层',destination_location:'高层原位'}],steps:[],details:[]}]})})
  });
  await flush();assert(element('title').textContent.includes('深度移库'));
  assert(element('title').textContent.includes('OR-Tools'));
  const content=JSON.stringify(element('tasks'));
  assert(content.includes('货物流转顺序'));
  assert(content.includes('合并整托回原高层位'));
  assert(content.indexOf('高层原位')<content.indexOf('一层'));
  console.log('Deep mode request, preview clearing and staged high-floor-high result checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
