(() => {
  'use strict';
  const $=id=>document.querySelector('#algorithm-settings #'+id), defaults={backend:'heuristic',time_limit_s:60,threads:8,mip_gap:0.005,layer_weight:1};
  let current=typeof location!=='undefined'&&new URLSearchParams(location.search).get('module')==='relocation'?'relocation':'slotting', drafts={}, saved={}, loaded=false, busy=false, persisted=false, version=0, generation=0;
  const names={slotting:'入库推荐',picking_path:'拣货路径推荐',relocation:'快速移库'};
  function capture(){if(loaded){const gap=drafts[current].mip_gap;
    drafts[current]={backend:$('backend').value,time_limit_s:Number($('time-limit').value),threads:Number($('threads').value),layer_weight:Number($('layer-weight').value),
      mip_gap:current==='slotting'&&Number($('gap').value)!==Number((gap*100).toFixed(8))?Number($('gap').value)/100:gap,
      ...(current==='picking_path'?{heuristic_algorithm:$('heuristic-algorithm').value}: {})};}}
  function same(a,b){return [...new Set([...Object.keys(a||{}),...Object.keys(b||{})])].every(key=>a?.[key]===b?.[key]);}
  function changed(){return !same(drafts[current],saved[current]);}
  function support(){
    const slider=$('layer-weight');slider.disabled=!loaded||busy;$('layer-weight-value').textContent=slider.value;
    slider.setAttribute('style','--distance-progress:'+((Number(slider.value)-1)/9*100)+'%');
    const backend=$('backend').value, picking=current==='picking_path', heuristic=picking&&backend==='heuristic';
    // 线程数仅COPT可配置；OR-Tools入库SCIP固定单线程、出库CP-SAT固定8线程，启发式为单线程。
    $('threads-field').hidden=backend!=='copt';$('threads').disabled=backend!=='copt';
    $('heuristic-algorithm-field').hidden=!heuristic;$('heuristic-algorithm').disabled=!heuristic;
    $('heuristic-algorithm-help').textContent=$('heuristic-algorithm').value==='ALNS'?'ALNS：可尝试复杂、较大规模场景，当前效果待验证。':'VNS：用于简单、较小规模场景。';
    $('gap-field').hidden=picking||current==='relocation'||backend==='heuristic';$('gap').disabled=$('gap-field').hidden;
    $('threads-help').textContent='立体库启发式为单线程，threads及mip_gap不生效。';
    $('time-help').textContent='启发式在规划循环检查截止时间；超时返回失败并保存记录。不含数据准备及结果保存时间。';
    $('backend-help').textContent=backend==='heuristic'?'已接入立体库页面规划，结果不保证全局最优。':backend==='copt'?(picking?'联合优化分托和托内路径，最小化完整出库距离。需要有效COPT许可。':'已接入入库规划：最大化上架箱数，其次最短距离，层位偏好用于同优方案。需要有效COPT许可。'):'当前立体库规则尚不支持此后端。';
    if(heuristic){
      $('time-help').textContent='选货与路径搜索共用时间上限；超时保留已有完整可行方案，不保证全局最优。';
    }else if(!picking&&backend==='ortools'){
      $('backend-help').textContent='一托一位时使用最小费用匹配；允许混托时使用 SCIP（固定单线程）。依次优化上架箱数、距离和层位偏好。';
      $('time-help').textContent='建模与求解共用时限；SCIP 超时保留已有可行解。';
    }else if(picking&&backend==='ortools'){
      $('backend-help').textContent='使用 OR-Tools CP-SAT（固定8线程）联合优化分托和托内路径，最小化完整出库距离。';
      $('time-help').textContent='选货、建模和求解共用时间上限；若已有完整可行路径则保留。';
    }else if(picking&&backend==='copt'){
      $('threads-help').textContent='COPT使用配置线程数。';
      $('time-help').textContent='选货、建模和求解共用时间上限；若已有完整可行路径则保留。';
    }else if(backend==='copt'){
      $('backend-help').textContent='入库使用整托聚合、环境复用、批量读取及精确距离缓存；数量优先，其次距离，再次层位偏好。';
      $('threads-help').textContent='线程数用于单个模型内部；合并目标使用零间隙，所设相对间隙仅用于回退三阶段后的偏好目标。';
      $('time-help').textContent='建模与求解共用时限，不含排队；每进程串行求解，最多排队8个请求，超出提示繁忙。';
    }
    if(current==='relocation'){
      $('backend-help').textContent=backend==='heuristic'?'在限定搬运范围内，按搬箱量少、再就近的顺序选择互不冲突的移库建议。':'在限定搬运范围内选择本批任务，再依次减少搬箱量、搬运距离和托盘动作。'+(backend==='copt'?'需要有效COPT许可。':'SCIP固定单线程。');
      $('threads-help').textContent='线程数用于COPT单个模型。';
      $('time-help').textContent='候选计算与任务选择共用时间上限，不含文件准备和结果保存。';
    }
    $('dirty').textContent=changed()?'有未保存修改':'未修改';
    $('save').disabled=!loaded||busy;
  }
  function render(){
    const value=drafts[current];$('module-title').textContent=names[current];$('save').textContent=current==='slotting'?'保存入库配置':current==='relocation'?'保存移库配置':'保存拣货配置';
    $('layer-weight').value=value.layer_weight;
    $('heuristic-algorithm').value=value.heuristic_algorithm||'VNS';$('backend').value=value.backend;$('time-limit').value=value.time_limit_s;$('threads').value=value.threads;$('gap').value=Number((value.mip_gap*100).toFixed(8));
    document.querySelectorAll('[role=tab]').forEach(tab=>{const active=tab.dataset.module===current;tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1;if(active)$('panel').setAttribute('aria-labelledby',tab.id);});
    $('algorithm-status').textContent=persisted?'已读取后端配置 · 版本 '+version+'；立体库启发式已接入规划。':'当前显示初始值，尚未保存到后端。';support();
  }
  document.querySelectorAll('[role=tab]').forEach(tab=>{
    tab.onclick=()=>{if(!loaded||busy)return;capture();current=tab.dataset.module;render();};
    tab.onkeydown=event=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){event.preventDefault();const tabs=Array.from(document.querySelectorAll('[role=tab]'));const i=tabs.indexOf(tab);const target=event.key==='Home'?tabs[0]:event.key==='End'?tabs[tabs.length-1]:tabs[(i+(event.key==='ArrowLeft'?-1:1)+tabs.length)%tabs.length];target.click();target.focus();}};
  });
  $('settings-form').oninput=()=>{capture();support();};$('backend').onchange=()=>{
    if(current==='picking_path'&&$('backend').value==='ortools'){
      $('time-limit').value=10;
    }
    capture();support();
  };
  $('defaults').onclick=()=>{if(!loaded||busy)return;capture();drafts[current]=current==='slotting'?{...defaults,time_limit_s:10,threads:1}:current==='relocation'?{...defaults}:{...defaults,heuristic_algorithm:'VNS'};render();$('algorithm-status').textContent='已恢复当前 tab 的初始值，点击保存后写入后端。';};
  $('settings-form').onsubmit=async event=>{
    event.preventDefault();if(!loaded||busy)return;capture();
    if(!$('settings-form').reportValidity())return;
    const module=current, values={...drafts[current]};busy=true;window.settingsContext.lock(true);support();$('defaults').disabled=true;$('algorithm-status').textContent='正在保存…';
    try{
      const response=await fetch('/whshelve/api/settings/'+module+window.settingsContext.query(),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)});const data=await response.json();
      if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'配置无效，请检查数值范围。');
      saved[module]={...data[module]};version=data.version;persisted=true;
      $('algorithm-status').textContent='配置已保存 · 版本 '+version+'；下次规划使用此配置。';
    }catch(error){$('algorithm-status').textContent='保存失败：'+error.message;}
    finally{busy=false;window.settingsContext.lock(false);$('defaults').disabled=false;support();}
  };
  async function load(){const requestId=++generation;loaded=false;drafts={};saved={};$('save').disabled=true;try{
    const response=await fetch('/whshelve/api/settings'+window.settingsContext.query());const data=await response.json();if(!response.ok)throw new Error(data.detail||'请求失败');
    if(requestId!==generation)return;
    saved={slotting:{...data.slotting},picking_path:{...data.picking_path},relocation:{...defaults,...data.relocation}};drafts=Object.fromEntries(Object.entries(saved).map(([k,v])=>[k,{...v}]));persisted=data.persisted;version=data.version;loaded=true;render();
  }catch(error){if(requestId===generation)$('algorithm-status').textContent='配置读取失败：'+error.message+' 可切换项目重试。';}}
  const canSwitch=()=>{capture();return !busy&&['slotting','picking_path','relocation'].every(module=>same(drafts[module],saved[module]));};
  canSwitch.message=()=>busy?'算法设置正在保存，请等待完成后再切换。':'算法设置有未保存修改，请先保存对应的入库、拣货或移库配置后再切换。';
  window.settingsContext.guards.push(canSwitch);
  window.addEventListener('settings-scope-changed',load);
  window.settingsContext.ready.then(load);
})();
