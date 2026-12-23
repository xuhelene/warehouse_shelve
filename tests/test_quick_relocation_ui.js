const assert=require('assert');
const fs=require('fs');
const vm=require('vm');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const html=fs.readFileSync('apps/static/relocation.html','utf8');
const entry=html.match(/<script src="(\/whshelve\/static\/relocation\.js)(?:\?[^\"]*)?"/);
assert(entry,'快速移库页面必须引用自己的脚本');
assert(!html.includes('/static/slotting.js'),'移除订单和SKU上传控件后不能加载入库脚本');

(async()=>{
  const elements=new Map(),listeners={},pending=[],layouts=[],projectDraws=[];
  let window;
  const get=id=>{if(!elements.has(id))elements.set(id,{value:'',hidden:true,disabled:false,files:[],addEventListener(name,fn){this[name]=fn;}});return elements.get(id);};
  for(const [k,v] of Object.entries({'max-columns':'10','max-tasks':'10'}))get(k).value=v;
  get('layout').contentWindow={warehousePreview:{setData:data=>layouts.push(data),setProjectSlots:ids=>projectDraws.push(ids)}};
  vm.runInNewContext(fs.readFileSync(entry[1].replace('/whshelve/','apps/'),'utf8'),{
    document:{getElementById:get},window:window={warehouseConfigScope:{org_code:'12',warehouse_code:'WH01',project_code:'12',project_codes:{'老窖城配项目':'12'}},addEventListener:(k,fn)=>listeners[k]=fn},
    URLSearchParams,FormData:class{append(){}},fetch:(url,options)=>new Promise(resolve=>pending.push({url,options,resolve}))
  });
  assert(get('plan').disabled);
  const respond=(request,data)=>request.resolve({ok:true,json:async()=>data});
  respond(pending[0],{rows:[{slot_id:'C15-1-2',warehouse_code:'WH01',project_name:'泸州荆楚项目'},
    {slot_id:'C15-1-1',warehouse_code:'WH01',project_name:'老窖城配项目'}]});respond(pending[1],{relocation:{backend:'heuristic'}});await flush();
  get('inventory-file').onchange({target:{files:[{name:'inventory.xlsx'}]}});
  respond(pending[2],{filename:'inventory.xlsx',warehouse:{org_code:'12',warehouse_code:'WH01'},rows:[{sku_id:'A',name:'A',slot_id:'C15-1-2',warehouse_code:'WH01',project_name:'老窖城配项目',base_quantity:'4',base_unit:'箱'}]});await flush();
  assert.equal(get('plan').disabled,false);
  assert.equal(layouts.at(-1).inventory.length,1,'上传后库存同步到布局');
  const first=get('plan-form').onsubmit({preventDefault(){}});await flush();
  const payload=JSON.parse(pending[3].options.body);
  assert.equal(payload.specs,undefined);assert.equal(payload.options.max_columns,10);
  assert.equal(payload.options.backend,undefined);assert.equal(payload.options.max_manual_boxes,undefined);
  assert(get('settings-link').href.includes('module=relocation'));
  respond(pending[3],{status:'feasible',message:'已生成1项建议',run_id:'a'.repeat(32),
    tasks:[{source_slot:'C15-1-2',floor_slot:'C15-1-1',destination_slot:'C15-1-1',freed_slot:'C15-1-2',details:[]}],
    remaining_inventory:[{sku_id:'A',slot_id:'C15-1-1',warehouse_code:'WH01',project_name:'老窖城配项目',base_quantity:'4',base_unit:'箱'}]});await first;
  assert.equal(get('result-link').hidden,false);
  assert.deepEqual(Array.from(layouts.at(-1).clearingSlots),['C15-1-2']);
  assert.equal(layouts.at(-1).relocationTasks[0].destination_slot,'C15-1-1');
  assert(projectDraws.at(-1).includes('C15-1-2'),'预计清空后仍保留已借用源位的可见性');
  get('plan-form').input({target:{type:'number'}});
  assert.equal(get('result-link').hidden,true,'参数变化必须隐藏旧结果');
  assert.equal(layouts.at(-1).clearingSlots.length,0,'修改参数后清除旧待清空标记');
  const second=get('plan-form').onsubmit({preventDefault(){}});await flush();
  listeners['warehouse-config-loading']();
  respond(pending[4],{status:'feasible',message:'旧输入的结果',run_id:'b'.repeat(32)});await second;
  assert.equal(get('result-link').hidden,true,'规划中输入变化不能显示旧快照结果');

  window.warehouseConfigScope={org_code:'12',warehouse_code:'WH02',project_code:'P',project_codes:{}};
  get('inventory-details').disabled=false;
  const count=pending.length;listeners['warehouse-config-saved']();
  assert(get('layout').src.includes('warehouse_code=WH02'));
  assert(pending[count].url.includes('/locations?org_code=12&warehouse_code=WH02'));
  assert.equal(get('inventory-status').textContent,'仓库已切换，请重新上传');
  assert(get('plan').disabled,'其他仓库的库存不能继续使用');

  const view=new Map();
  const node=()=>({children:[],style:{},append(n){this.children.push(n);}});
  const element=id=>{if(!view.has(id))view.set(id,node());return view.get(id);};
  const task={task_no:1,returns_full_pallet:true,source_location:'高层',floor_location:'一层',base_location:'高层',destination_location:'高层',freed_location:'一层',
    source_boxes:24,floor_boxes:8,base_layers:3,added_layers:1,max_layers:4,remaining_layers:1,manual_boxes:8,pallet_moves:3,total_distance:3.4,steps:['合并后放回原高层'],details:[]};
  vm.runInNewContext(fs.readFileSync('apps/static/relocation-result.js','utf8'),{
    document:{getElementById:element,createElement:node},location:{pathname:'/relocation-results/'+ 'a'.repeat(32)},
    fetch:async()=>({ok:true,json:async()=>({status:'feasible',project_name:'项目',message:'建议',summary:{task_count:1,net_saved_slots:1,occupied_before:2,occupied_after:1},tasks:[task],skipped:[],full_pallet_count:3,warnings:['未执行']})})
  });
  await flush();assert.equal(element('tasks').children.length,1);
  assert(element('summary').textContent.includes('2 → 1'));
  assert(element('tasks').children[0].children.some(n=>String(n.textContent).includes('最终存放：高层；腾空：一层')));
  assert(element('rejections').textContent.includes('3个货位已满托'));
  console.log('Quick relocation upload, stale-result and result-render checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
