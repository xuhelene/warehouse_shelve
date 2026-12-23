const assert=require('assert'),fs=require('fs'),vm=require('vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const element=()=>({value:'',textContent:'',hidden:false,options:[],children:[],files:[{}],append(...c){this.children.push(...c);},replaceChildren(...c){this.children=c;}});
function page(hidden){
  const nodes=new Map(),calls=[],listeners={},get=id=>{if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);};
  get('org').options=[{value:'12',text:'武汉'},{value:'30',text:'测试组织'}];
  const context={scope:{org_code:'12',warehouse_code:'WH01',project_code:'P'},ready:Promise.resolve()};
  const window={settingsContext:context,addEventListener:(name,run)=>{listeners[name]=run;}};
  vm.runInNewContext(fs.readFileSync('apps/static/layout-import.js','utf8'),{
    window,URLSearchParams,confirm:()=>true,Option:function(text){this.text=text;},FormData:class{append(){}},
    document:{getElementById:get,createElement:element,querySelector:()=>({hidden})},
    fetch:async(url,options)=>{
      calls.push([options?.method||'GET',url]);
      const data=url.includes('/activate')?{org_code:'31',warehouse_code:'WH10',slot_count:5}:
        url.endsWith('/drafts')?{draft_id:'d',is_new:true,warehouse_code:'WH10',racks:['C1'],slot_count:5,projects:{新:5},warnings:[],conflicts:[]}:
        url.includes('/restore')?{slot_count:7}:
        {current:{revision:url.includes('WH01')?'R1':'R9',slot_count:7},backups:[{id:'b',created_at:'2026-12-23T10:00:00',layout_revision:'R0',slot_count:7}]};
      return {ok:true,status:200,json:async()=>data};
    },
  });
  return {get:id=>get('layout-'+id),calls,context,change:()=>listeners['settings-scope-changed']()};
}
(async()=>{
  const closed=page(true);await tick();
  assert.equal(closed.calls.length,0,'未开放时不请求导入接口');
  const p=page(false);await tick();await tick();
  assert.equal(p.get('org-code').value,'12');assert.equal(p.get('org-name').value,'武汉');
  assert(p.get('current').textContent.includes('R1'));
  p.context.scope={...p.context.scope,project_code:'Q'};p.change();await tick();
  assert.equal(p.calls.length,1,'只切换项目不重新读取备份');
  p.context.scope={org_code:'30',warehouse_code:'WH09',project_code:'N'};p.change();await tick();await tick();
  assert.equal(p.get('org-code').value,'30');assert(p.get('current').textContent.includes('R9'),'备份跟随顶部仓库');
  await p.get('backups').children[0].children.at(-1).children[0].onclick();
  assert(p.calls.some(([method,url])=>method==='POST'&&url.endsWith('/restore?org_code=30&warehouse_code=WH09')));
  assert(p.get('result').textContent.includes('已恢复仓库 WH09'));
  p.get('org-code').value='31';p.get('org-name').value='新组织';
  p.context.scope={org_code:'12',warehouse_code:'WH01',project_code:'P'};p.change();await tick();await tick();
  assert.equal(p.get('org-code').value,'31','用户填写的组织不被切换仓库覆盖');
  await p.get('form').onsubmit({preventDefault(){}});
  assert.equal(p.get('review').hidden,false);
  await p.get('activate').onclick();
  assert.equal(p.get('review').hidden,true);
  assert(p.get('result').textContent.includes('已启用仓库 WH10'));
  assert.equal(p.get('result').children.at(-1).href,'/whshelve/settings?org_code=31&warehouse_code=WH10');
  console.log('Layout import section UI checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
