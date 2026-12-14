(() => {
  'use strict';
  const root=document.getElementById('turnover-settings')||document;
  const $=id=>root.querySelector('#'+id);
  const context=window.settingsContext;
  let busy=false, settings={enabled:false,source:'recent'};
  function controls(){
    const locked=busy||!!(context&&!context.scope);
    $('turnover-enabled').checked=settings.enabled;$('turnover-enabled').disabled=locked;
    $('turnover-source').value=settings.source;$('turnover-source').disabled=locked||!settings.enabled;
    $('calculation-options').hidden=!settings.enabled;$('calculation-options').disabled=locked||!settings.enabled;
    $('recent-fields').hidden=settings.source!=='recent';$('update-form').hidden=settings.source!=='history';
    root.querySelectorAll('button').forEach(button=>button.disabled=locked||!settings.enabled);
  }
  function render(data){
    $('rows').replaceChildren();
    if(!settings.enabled){$('summary').textContent='未开启周转等级计算：整托在第2—5层按水平距离＋加权层间距离就近分配，尾板规则保留。';return;}
    if(data && data.rows.some(row=>!row.owner_code || row.movement_boxes==null)){
      $('summary').textContent='当前结果为旧口径，请计算过去30日或上传完整订单历史重新计算入库+出库累计贡献等级。';return;
    }
    $('summary').textContent=data?`${data.start_date} 至 ${data.end_date} · ${data.outbound_rows} 条出库明细 · ${data.sku_count} 个仓库/货主/SKU组合 · 文件：${data.filename}`:'尚无结果，请计算过去30日或上传订单历史。';
    if(data&&!data.rows.length)$('summary').textContent+=' · 过去30日没有作业记录，未评级货品按低周转规则处理；可切换上传历史订单。';
    if(!data)return;
    for(const row of data.rows){
      const tr=document.createElement('tr');
      for(const key of ['warehouse_code','owner_code','sku_id','movement_boxes','rank','grade']){
        const td=document.createElement('td');td.textContent=row[key];td.style.padding='8px 20px 8px 0';tr.append(td);
      }
      $('rows').append(tr);
    }
  }
  async function request(url,options){
    if(context)url+=context.query();
    const response=await fetch(url,options), data=await response.json();
    if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'请求参数无效');
    return data;
  }
  async function run(action){
    if(busy)return;
    if(context&&!context.scope){$('status').textContent='请先选择组织、仓库和项目。';return;}
    busy=true;context?.lock(true);controls();
    $('status').textContent='正在处理…';
    try{
      await action();
    }catch(error){$('status').textContent='处理失败：'+error.message;}
    finally{busy=false;context?.lock(false);controls();}
  }
  function configure(){
    const values={enabled:$('turnover-enabled').checked,source:$('turnover-source').value};
    return run(async()=>{settings=await request('/whshelve/api/sku-turnover/settings',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)});
      render(settings.enabled?await request('/whshelve/api/sku-turnover'):null);$('status').textContent='设置已保存，下次规划生效。';});
  }
  $('turnover-enabled').onchange=configure;$('turnover-source').onchange=configure;
  $('sample').onclick=()=>{
    if(!settings.enabled)return;
    return run(async()=>{render(await request('/whshelve/api/sku-turnover/recent',{method:'POST'}));$('status').textContent='过去30日计算完成，输入和结果已保存。';});
  };
  $('update-form').onsubmit=event=>{
    event.preventDefault();if(!settings.enabled)return;
    if(!$('file').files[0]){$('status').textContent='请先选择订单历史文件。';return;}
    const body=new FormData();body.append('file',$('file').files[0]);
    return run(async()=>{render(await request('/whshelve/api/sku-turnover/update',{method:'POST',body}));$('status').textContent='历史订单计算完成，输入和结果已保存。';});
  };
  function load(){
    settings={enabled:false,source:'recent'};render(null);$('file').value='';
    return run(async()=>{const [config,data]=await Promise.all([request('/whshelve/api/sku-turnover/settings'),request('/whshelve/api/sku-turnover')]);
      settings=config;render(data);$('status').textContent='读取完成。';});
  }
  if(context){context.guards.push(()=>!busy);window.addEventListener('settings-scope-changed',load);context.ready.then(load);}
  else load();
})();
