import { API_BASE_URL, api } from '../services/apiClient.js';
import { createInitialState, HIGH_RISK } from '../state/appState.js';
import { createDashboardCharts } from '../components/chartRegistry.js';

const state = createInitialState();
const { trendChart, spectrumChart, sinrChart, comparisonChart } = createDashboardCharts();
const AGENT_MEMORY_KEY = 'em-ai-agent-history-v1';
function loadAgentHistory(){
  try{
    const value=JSON.parse(localStorage.getItem(AGENT_MEMORY_KEY)||'[]');
    return Array.isArray(value)?value.filter(item=>['user','assistant'].includes(item?.role)&&typeof item?.content==='string').slice(-12):[];
  }catch{return []}
}
const uiState = { activePage: 'live', experimentPage: 1, casePage: 1, pageSize: 5, spectrumView: 'waterfall', llmWorkflow: 'scenario', agentCollapsed: true, agentHistory: loadAgentHistory(), pendingScenarioDraft: null, timeline: { playing: true, timeS: 0, maxS: 3600, baseTime: null, baseScenarioId: null } };
const LLM_WORKFLOWS = {
  scenario: { index: '01', title: '创建场景', description: '一句话生成可校验的仿真草案', label: '描述你想创建的仿真场景', action: '生成并校验场景草案', sample: '生成50颗卫星、2个地面站、1个14GHz同频干扰源，功率42dBm' },
  attribution: { index: '02', title: '解释风险', description: '用反事实实验定位链路风险来源', action: '分析风险来源' },
  report: { index: '03', title: '生成简报', description: '汇总重点链路、冲突与预测趋势', action: '生成态势简报' },
};
    function formatNumber(v,d=2){return Number.isFinite(Number(v))?Number(v).toFixed(d):'-'}
    function formatPercent(v){return `${formatNumber((Number(v)||0)*100,1)}%`}
    function parseCsvStrings(v){return v.split(',').map(s=>s.trim()).filter(Boolean)}
    function parseCsvNumbers(v){return parseCsvStrings(v).map(Number).filter(v=>!Number.isNaN(v))}
    function riskWeight(level){return {normal:0,mild:1,moderate:2,severe:3,unavailable:4}[level]??0}
    function riskClass(level){return `risk-${level||'normal'}`}
    function riskColor(level,alpha=.82){const colors={normal:`rgba(52,211,153,${alpha})`,mild:`rgba(96,165,250,${alpha})`,moderate:`rgba(251,191,36,${alpha})`,severe:`rgba(248,113,113,${alpha})`,unavailable:`rgba(239,68,68,${alpha})`};return colors[level]||colors.normal}
    function displayLinkId(id){return (id||'').replace(/^isl_/,'')}
    function formatValue(v,d=2,unit=''){return Number.isFinite(Number(v))?`${Number(v).toFixed(d)}${unit}`:'-'}
    function formatBer(v){const n=Number(v);if(!Number.isFinite(n))return '-';return n<0.001?n.toExponential(2):n.toFixed(6)}
    function formatList(items){return (items||[]).filter(Boolean).join(', ')||'-'}
    function cleanDisplayText(value){return String(value??'-').replace(/\r/g,'').replace(/^\s{0,3}#{1,6}\s+/gm,'').replace(/\*\*(.*?)\*\*/g,'$1').replace(/`([^`]+)`/g,'$1').replace(/^\s*[-*]\s+/gm,'• ').replace(/ {2,}\n/g,'\n').trim()||'-'}
    function responseBasis(result){
      const online=result?.mode==='online';
      const provider=result?.provider|| (online?'在线兼容模型':'local-rules');
      const model=result?.model||provider;
      const source=online?`在线 LLM · ${provider} / ${model}`:'离线规则 · 本地确定性计算与仿真证据';
      const detail=online
        ? '模型仅负责组织中文说明；数值、链路和风险证据来自仿真与规则引擎。'
        : (result?.error_type?`在线调用失败（${result.error_type}），已自动降级。`:'当前未调用在线模型，结果由本地规则生成。');
      return {source,detail,online};
    }
    function renderSafePanel(target,meta,sections=[],result=null){
      if(!target)return;
      target.replaceChildren();
      const status=document.createElement('div');status.className='agent-result-meta';status.textContent=meta||'-';target.appendChild(status);
      if(result){
        const basis=responseBasis(result);const block=document.createElement('section');block.className=`agent-answer-basis ${basis.online?'is-online':'is-offline'}`;
        const title=document.createElement('strong');title.textContent='回答依据';
        const source=document.createElement('span');source.textContent=basis.source;
        const detail=document.createElement('small');detail.textContent=basis.detail;
        block.append(title,source,detail);target.appendChild(block);
      }
      sections.forEach(section=>{
        const block=document.createElement('section');block.className='agent-result-section';
        const heading=document.createElement('div');heading.className='agent-result-title';heading.textContent=section.title||'';block.appendChild(heading);
        const body=document.createElement('div');body.className=section.subtle===false?'agent-result-body is-primary':'agent-result-body';
        body.textContent=Array.isArray(section.content)?section.content.filter(Boolean).map(cleanDisplayText).join('\n'):cleanDisplayText(section.content);block.appendChild(body);target.appendChild(block);
      });
    }
    function persistAgentHistory(){
      uiState.agentHistory=uiState.agentHistory.slice(-12);
      try{localStorage.setItem(AGENT_MEMORY_KEY,JSON.stringify(uiState.agentHistory))}catch{}
    }
    function renderAgentConversation(){
      const target=document.getElementById('agentConversation');if(!target)return;
      target.replaceChildren();
      if(!uiState.agentHistory.length){
        const welcome=document.createElement('div');welcome.className='agent-welcome';welcome.textContent='你好，我是电磁态势 AI Agent。可以继续追问风险原因、预测趋势或频谱冲突。';target.appendChild(welcome);return;
      }
      uiState.agentHistory.forEach(item=>{
        const row=document.createElement('div');row.className=`agent-message agent-message--${item.role}`;
        const avatar=document.createElement('span');avatar.className='agent-message-avatar';avatar.textContent=item.role==='user'?'你':'AI';
        const bubble=document.createElement('div');bubble.className='agent-message-bubble';bubble.textContent=cleanDisplayText(item.content);
        row.append(avatar,bubble);target.appendChild(row);
      });
      target.scrollTop=target.scrollHeight;
    }
    function clearAgentMemory(){uiState.agentHistory=[];persistAgentHistory();renderAgentConversation()}
    function llmMeta(result,label){const mode=result.mode==='online'?'AI 增强':'本地规则';const seconds=Number(result.latency_ms)>0?`${formatNumber(Number(result.latency_ms)/1000,1)} 秒`:'即时';const labelText=statusLabel(result,label);return `${labelText} · ${mode} · 置信度 ${formatPercent(result.confidence)} · ${seconds}`}
    function firstDefined(...items){return items.find(i=>i!==undefined&&i!==null&&i!=='')}
    function clampPage(page,totalPages){return Math.min(Math.max(Number(page)||1,1),Math.max(totalPages,1))}
    function paginateItems(items,page,pageSize){const totalPages=Math.max(Math.ceil(items.length/pageSize),1);const safePage=clampPage(page,totalPages);const start=(safePage-1)*pageSize;return {items:items.slice(start,start+pageSize),page:safePage,totalPages,total:items.length}}
    function renderPager(id,page,totalPages,total,onClickPrefix){
      const target=document.getElementById(id);if(!target)return;
      if(total<=uiState.pageSize){target.innerHTML='';return}
      const buttons=[];
      buttons.push(`<button onclick="${onClickPrefix}${page-1})" ${page<=1?'disabled':''}>上一页</button>`);
      for(let i=1;i<=totalPages;i++){buttons.push(`<button class="${i===page?'active':''}" onclick="${onClickPrefix}${i})">${i}</button>`)}
      buttons.push(`<button onclick="${onClickPrefix}${page+1})" ${page>=totalPages?'disabled':''}>下一页</button>`);
      target.innerHTML=`<span>共 ${total} 条，${page} / ${totalPages} 页</span><div class="pager-controls">${buttons.join('')}</div>`
    }
    function setListPage(type,page){
      if(type==='experiment'){const totalPages=Math.max(Math.ceil(state.experiments.length/uiState.pageSize),1);uiState.experimentPage=clampPage(page,totalPages);renderExperimentList();return}
      const totalPages=Math.max(Math.ceil((state.currentExperiment?.cases||[]).length/uiState.pageSize),1);uiState.casePage=clampPage(page,totalPages);renderCaseList()
    }
    function resizeCharts(){trendChart.resize();spectrumChart.resize();sinrChart.resize();comparisonChart.resize()}
    function switchPage(page){uiState.activePage=page;document.querySelectorAll('.page').forEach(item=>item.classList.toggle('active',item.id===`page-${page}`));document.querySelectorAll('.tab-button').forEach(item=>item.classList.toggle('active',item.dataset.page===page));setTimeout(resizeCharts,80)}
    function initPageTabs(){document.querySelectorAll('.tab-button[data-page]').forEach(button=>button.addEventListener('click',()=>switchPage(button.dataset.page)))}
    function visibleIslLinks(){return (state.currentSnapshot?.links||[]).filter(i=>i.visible&&i.link_type==='isl')}
    function appendLiveTrend(snapshot, alertCount=0){
      if(!snapshot)return;
      const visible=(snapshot.links||[]).filter(i=>i.visible);
      const highRisk=visible.filter(i=>HIGH_RISK.includes(i.risk_level));
      const timestamp=snapshot.timestamp||new Date().toISOString();
      const last=state.liveTrend[state.liveTrend.length-1];
      if(last&&last.timestamp===timestamp)return;
      state.liveTrend.push({
        timestamp,
        visible_link_count:visible.length,
        average_sinr_db:Number(snapshot.kpi?.average_sinr_db??(visible.reduce((sum,i)=>sum+(Number(i.sinr_db)||0),0)/Math.max(visible.length,1))),
        high_risk_link_count:highRisk.length,
        alert_count:Number(alertCount)||0,
        severe_alert_count:0
      });
      state.liveTrend=state.liveTrend.slice(-80);
    }
    function linkEndpointsSelected(link){return link&&(link.source_id===state.selectedSatelliteId||link.target_id===state.selectedSatelliteId)}
    function renderBudgetSummary(link){
      if(!link)return '';
      const perf=link.performance_metrics||{};const budget=link.link_budget||{};const loss=link.propagation_loss||{};const availability=link.availability||{};
      const consistency=link.physical_consistency||{};const activeJammers=link.active_jammers||[];
      const passed=consistency.passed===false?'需复核':'通过';
      const violations=(consistency.violations||[]).slice(0,3).join(', ');
      const rows=[
        ['SNR',formatValue(firstDefined(perf.snr_db,link.snr_db),1,' dB')],
        ['SINR',formatValue(firstDefined(perf.sinr_db,link.sinr_db),1,' dB')],
        ['INR',formatValue(firstDefined(perf.inr_db,link.inr_db),1,' dB')],
        ['BER',formatBer(firstDefined(perf.ber,link.ber))],
        ['容量',formatValue(firstDefined(perf.capacity_mbps,link.capacity_mbps),1,' Mbps')],
        ['可用性',`${formatValue(firstDefined(availability.percent,perf.availability_percent),1,'%')} ${availability.state||''}`],
        ['接收功率',formatValue(firstDefined(budget.received_signal_dbm,link.rx_power_dbm),1,' dBm')],
        ['噪声功率',formatValue(firstDefined(budget.noise_power_dbm,link.noise_power_dbm),1,' dBm')],
        ['干扰功率',formatValue(firstDefined(budget.interference_power_dbm,link.interference_power_dbm),1,' dBm')],
        ['总损耗',formatValue(loss.total_loss_db,1,' dB')],
        ['FSPL',formatValue(loss.free_space_loss_db,1,' dB')],
        ['传播时延',formatValue(link.propagation_delay_ms,2,' ms')],
        ['多普勒',formatValue(firstDefined(link.doppler_hz,link.doppler_shift_hz),1,' Hz')],
        ['物理一致性',`${passed}${violations?` | ${violations}`:''}`],
        ['活跃干扰源',activeJammers.length?activeJammers.slice(0,3).join(', '):'-'],
        ['ITU参考',Object.keys(loss.references||{}).join(', ')||'P.525/P.676/P.618/P.838']
      ];
      return `<div class="mini-title">链路预算</div>${rows.map(([a,b])=>`<div class="info-row"><span>${a}</span><span>${b}</span></div>`).join('')}`
    }
    function renderRiskReasons(link){
      const explanations=state.currentSnapshot?.spectrum_resources?.risk_explanations||[];
      const item=explanations.find(i=>i.link_id===link?.link_id);
      if(!item||!(item.reasons||[]).length)return '<div class="mini-title">风险溯源</div><div class="empty">暂无溯源条目。</div>';
      return `<div class="mini-title">风险溯源</div>${(item.reasons||[]).slice(0,4).map(i=>`<div class="alert-item">${i}</div>`).join('')}`
    }
    function linkAnalysis(link){
      if(!link)return state.globalExplanation||'-';
      const level=link.risk_level||'normal';
      const quality=HIGH_RISK.includes(level)?'链路质量偏低，需要重点关注。':'链路质量相对可用。';
      return `已选星间链路 ${displayLinkId(link.link_id)}：SINR=${formatNumber(link.sinr_db,1)}dB，距离=${formatNumber(link.range_km,1)}km，传播时延=${formatNumber(link.propagation_delay_ms,2)}ms，风险等级 ${level}。${quality}`
    }
    function renderLinkRows(links){
      if(!links.length)return '<div class="empty">该节点当前没有可见星间链路。</div>';
      return links.slice(0,8).map(link=>`<div class="link-row ${state.selectedLinkId===link.link_id?'active':''}" data-link-id="${link.link_id}"><div>${displayLinkId(link.link_id)}</div><div class="list-meta" style="margin-top:4px;"><span>SINR ${formatNumber(link.sinr_db,1)} dB</span><span class="${riskClass(link.risk_level)}">${link.risk_level}</span></div><div class="list-meta" style="margin-top:4px;"><span>${formatNumber(link.range_km,1)} km</span><span>${formatNumber(link.propagation_delay_ms,2)} ms</span></div></div>`).join('')
    }
    function renderSelectedInfo(){
      const target=document.getElementById('selectedInfo');
      const explanation=document.getElementById('liveExplanation');
      const selectedLink=(state.currentSnapshot?.links||[]).find(i=>i.link_id===state.selectedLinkId);
      if(selectedLink){
        target.innerHTML=[['链路',displayLinkId(selectedLink.link_id)],['端点',`${selectedLink.source_id} ⇄ ${selectedLink.target_id}`],['SINR',`${formatNumber(selectedLink.sinr_db,1)} dB`],['距离',`${formatNumber(selectedLink.range_km,1)} km`],['时延',`${formatNumber(selectedLink.propagation_delay_ms,2)} ms`],['频率',`${formatNumber((selectedLink.center_freq_hz||0)/1e9,2)} GHz`],['风险',`<span class="${riskClass(selectedLink.risk_level)}">${selectedLink.risk_level}</span>`]].map(([a,b])=>`<div class="info-row"><span>${a}</span><span>${b}</span></div>`).join('')+renderBudgetSummary(selectedLink)+renderRiskReasons(selectedLink);
        explanation.textContent=linkAnalysis(selectedLink);
        return
      }
      if(!state.selectedSatelliteId||!state.satellitePositions.has(state.selectedSatelliteId)){target.innerHTML='<div class="empty">点击卫星节点查看位置、相关星间链路与风险。</div>';explanation.textContent=state.globalExplanation||'-';return}
      const p=state.satellitePositions.get(state.selectedSatelliteId);
      const related=visibleIslLinks().filter(link=>link.source_id===p.entity_id||link.target_id===p.entity_id).sort((a,b)=>riskWeight(b.risk_level)-riskWeight(a.risk_level)||a.sinr_db-b.sinr_db);
      const worst=related[0];
      target.innerHTML=[['节点',p.entity_id],['纬度',`${formatNumber(p.latitude,3)}°`],['经度',`${formatNumber(p.longitude,3)}°`],['高度',`${formatNumber((p.altitude_m||0)/1000,1)} km`],['速度',`${formatNumber(p.velocity_m_s,1)} m/s`],['可见星间链路',related.length]].map(([a,b])=>`<div class="info-row"><span>${a}</span><span>${b}</span></div>`).join('')+`<div class="mini-title">相关链路（点击可分析）</div>${renderLinkRows(related)}`;
      explanation.textContent=worst?`已选卫星 ${p.entity_id}，当前关联 ${related.length} 条可见星间链路；最需关注 ${displayLinkId(worst.link_id)}，SINR=${formatNumber(worst.sinr_db,1)}dB，风险 ${worst.risk_level}。`:`已选卫星 ${p.entity_id}，当前没有可见星间链路。`;
    }
    function selectLink(linkId){state.selectedLinkId=linkId;const link=(state.currentSnapshot?.links||[]).find(i=>i.link_id===linkId);state.selectedSatelliteId=link?.source_id||null;renderSelectedInfo();applySelectionStyle();updateAgentContext()}
    function applySelectionStyle(){
      if(!state.viewer)return;
      const selectedLink=(state.currentSnapshot?.links||[]).find(i=>i.link_id===state.selectedLinkId);
      state.viewer.entities.values.forEach(entity=>{
        if(entity.point){
          const selectedEndpoint=selectedLink&&(entity.satelliteId===selectedLink.source_id||entity.satelliteId===selectedLink.target_id);
          const s=(entity.satelliteId&&entity.satelliteId===state.selectedSatelliteId)||selectedEndpoint;
          entity.point.pixelSize=s?13:(entity.surfacePoint?4:7);
          entity.point.color=s?Cesium.Color.YELLOW:(entity.surfacePoint?Cesium.Color.fromCssColorString('#22c55e'):Cesium.Color.fromCssColorString('#f87171'));
        }
        if(entity.polyline&&entity.linkId){
          const link=(state.currentSnapshot?.links||[]).find(i=>i.link_id===entity.linkId);
          const selected=entity.linkId===state.selectedLinkId;
          const related=linkEndpointsSelected(link);
          entity.polyline.width=selected?5:(related?3:(entity.defaultWidth||1.5));
          entity.polyline.material=Cesium.Color.fromCssColorString(selected?'rgba(250,204,21,.98)':(related?'rgba(56,189,248,.92)':riskColor(link?.risk_level,.58)));
        }
      })
    }
    function initViewer(){
      if(!window.Cesium){document.getElementById('selectedInfo').textContent='Cesium 未加载，三维视图不可用。';return}
      state.viewer=new Cesium.Viewer('cesiumContainer',{animation:false,timeline:false,baseLayerPicker:false,baseLayer:false,geocoder:false,homeButton:false,sceneModePicker:false,navigationHelpButton:false,infoBox:false,selectionIndicator:false,scene3DOnly:true});
      state.viewer.scene.globe.enableLighting=true;state.viewer.scene.fog.enabled=false;state.viewer.scene.backgroundColor=Cesium.Color.fromCssColorString('#050b15'); try{state.viewer.imageryLayers.removeAll();state.viewer.imageryLayers.addImageryProvider(new Cesium.UrlTemplateImageryProvider({url:'https://tile.openstreetmap.org/{z}/{x}/{y}.png',credit:'OpenStreetMap contributors',maximumLevel:19}))}catch(error){console.warn('Imagery provider unavailable, falling back to default globe.',error)}
      state.viewer.camera.setView({destination:Cesium.Cartesian3.fromDegrees(110,20,32000000),orientation:{heading:0,pitch:Cesium.Math.toRadians(-90),roll:0}});
      const handler=new Cesium.ScreenSpaceEventHandler(state.viewer.scene.canvas);
      handler.setInputAction((click)=>{const picked=state.viewer.scene.pick(click.position);if(!Cesium.defined(picked)||!picked.id){state.selectedSatelliteId=null;state.selectedLinkId=null;renderSelectedInfo();applySelectionStyle();return}if(picked.id.linkId){state.selectedLinkId=picked.id.linkId;const link=(state.currentSnapshot?.links||[]).find(i=>i.link_id===state.selectedLinkId);state.selectedSatelliteId=link?.source_id||null;renderSelectedInfo();applySelectionStyle();return}if(picked.id.satelliteId){state.selectedSatelliteId=picked.id.satelliteId;state.selectedLinkId=null;renderSelectedInfo();applySelectionStyle();return}state.selectedSatelliteId=null;state.selectedLinkId=null;renderSelectedInfo();applySelectionStyle()},Cesium.ScreenSpaceEventType.LEFT_CLICK)
    }
    function satCartesian(pos){return Cesium.Cartesian3.fromDegrees(pos.longitude,pos.latitude,Math.max(pos.altitude_m||0,350000))}
    function updateGlobe(positions){
      if(!state.viewer)return;state.viewer.entities.removeAll();state.satellitePositions.clear();
      positions.slice(0,1200).forEach(pos=>{if(pos.latitude==null||pos.longitude==null)return;state.satellitePositions.set(pos.entity_id,pos)});
      visibleIslLinks().slice(0,900).forEach(link=>{const a=state.satellitePositions.get(link.source_id);const b=state.satellitePositions.get(link.target_id);if(!a||!b)return;const width=HIGH_RISK.includes(link.risk_level)?2.6:1.4;state.viewer.entities.add({linkId:link.link_id,sourceId:link.source_id,targetId:link.target_id,defaultWidth:width,polyline:{positions:[satCartesian(a),satCartesian(b)],width,material:Cesium.Color.fromCssColorString(riskColor(link.risk_level,.58)),clampToGround:false}})});
      state.satellitePositions.forEach(pos=>{const sat=satCartesian(pos);const surface=Cesium.Cartesian3.fromDegrees(pos.longitude,pos.latitude,0);state.viewer.entities.add({position:sat,satelliteId:pos.entity_id,point:{pixelSize:7,color:Cesium.Color.fromCssColorString('#f87171'),outlineColor:Cesium.Color.WHITE,outlineWidth:1.5,disableDepthTestDistance:Number.POSITIVE_INFINITY}});state.viewer.entities.add({position:surface,satelliteId:pos.entity_id,surfacePoint:true,point:{pixelSize:4,color:Cesium.Color.fromCssColorString('#22c55e'),outlineColor:Cesium.Color.WHITE,outlineWidth:1}});state.viewer.entities.add({polyline:{positions:[surface,sat],width:1,material:Cesium.Color.fromCssColorString('rgba(96,165,250,0.22)')}})});
      applySelectionStyle();renderSelectedInfo()
    }
    function renderExperimentList(){
      const c=document.getElementById('experimentList');
      if(!state.experiments.length){c.innerHTML='<div class="empty">暂无实验记录。</div>';return}
      const page=paginateItems(state.experiments,uiState.experimentPage,uiState.pageSize);uiState.experimentPage=page.page;
      c.innerHTML=page.items.map(run=>{const active=state.currentExperiment&&state.currentExperiment.experiment_id===run.experiment_id;return `<div class="list-item ${active?'active':''}" onclick="selectExperiment('${run.experiment_id}')"><div style="font-size:13px;font-weight:600;margin-bottom:6px;">${run.config.name}</div><div class="list-meta"><span>${run.experiment_id}</span><span class="badge status-${run.status}">${run.status}</span></div><div class="list-meta" style="margin-top:6px;"><span>${run.completed_cases}/${run.total_cases||0} cases</span><span>${(run.created_at||'').slice(0,19).replace('T',' ')}</span></div></div>`}).join('');renderPager('experimentPager',page.page,page.totalPages,page.total,"setListPage('experiment',")
    }
    async function loadExperiments(selectId=null){state.experiments=await api('/api/v1/experiments');renderExperimentList();if(selectId)await selectExperiment(selectId);else if(state.currentExperiment)await selectExperiment(state.currentExperiment.experiment_id)}
    function renderExperimentSummary(){
      const stats=document.getElementById('summaryStats');const text=document.getElementById('summaryText');const sources=document.getElementById('dataSources');const run=state.currentExperiment;
      if(!run){stats.innerHTML='';text.textContent='请选择实验。';sources.innerHTML='';return}
      const avg=run.summary?.average_metrics||{};
      stats.innerHTML=[['实验状态',run.status],['批量组合',run.summary?.total_cases||0],['最佳补全',run.summary?.best_completion_method||'-'],['平均 SINR',`${formatNumber(avg.average_sinr_db)} dB`],['高风险识别',formatPercent(avg.future_high_risk_identification_accuracy)]].map(([a,b])=>`<div class="stat"><div class="stat-label">${a}</div><div class="stat-value">${b}</div></div>`).join('');
      text.textContent=run.summary?.generated_summary||'暂无摘要。';
      const map=new Map();(run.cases||[]).forEach(item=>(item.data_sources||[]).forEach(src=>map.set(`${src.source}|${src.data_version}`,src)));
      sources.innerHTML=Array.from(map.values()).map(src=>`<div class="pill">${src.source_type} | ${src.cache_status} | ${src.data_version||'-'}</div>`).join('')
    }
    function renderCaseList(){
      const c=document.getElementById('caseList');const run=state.currentExperiment;
      if(!run||!(run.cases||[]).length){c.innerHTML='<div class="empty">暂无 case。</div>';return}
      const page=paginateItems(run.cases,uiState.casePage,uiState.pageSize);uiState.casePage=page.page;
      c.innerHTML=page.items.map(item=>{const active=state.currentCase&&state.currentCase.case_id===item.case_id;return `<div class="list-item ${active?'active':''}" onclick="selectCase('${item.case_id}')"><div style="font-size:13px;font-weight:600;margin-bottom:6px;">${item.case_id}</div><div class="list-meta"><span>${item.scenario_id}</span><span>obs ${item.observation_rate}</span></div><div class="list-meta" style="margin-top:6px;"><span>pred ${item.prediction_horizon_sec}s</span><span>steps ${item.simulation_steps}</span></div></div>`}).join('');renderPager('casePager',page.page,page.totalPages,page.total,"setListPage('case',")
    }
    async function selectExperiment(experimentId){state.currentExperiment=await api(`/api/v1/experiments/${experimentId}`);uiState.casePage=1;renderExperimentList();renderExperimentSummary();renderCaseList();if(state.currentExperiment.cases&&state.currentExperiment.cases.length)await selectCase(state.currentExperiment.cases[0].case_id);else{state.currentCase=null;state.currentReplay=null;renderReplayPoint();renderComparison();renderTrendChart()}}
    async function selectCase(caseId){if(!state.currentExperiment)return;state.currentCase=state.currentExperiment.cases.find(item=>item.case_id===caseId)||null;state.currentReplay=await api(`/api/v1/experiments/${state.currentExperiment.experiment_id}/cases/${caseId}/replay`);renderCaseList();renderComparison();renderTrendChart();setupReplay()}
    function renderComparison(){
      const box=document.getElementById('comparisonTable');const comparison=state.currentCase?.comparison||[];
      if(!comparison.length){box.innerHTML='<div class="empty">暂无算法对比。</div>';comparisonChart.clear();return}
      comparisonChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},legend:{textStyle:{color:'#94a3b8'}},xAxis:{type:'category',data:comparison.map(i=>i.completion_method),axisLabel:{color:'#94a3b8'}},yAxis:[{type:'value',name:'RMSE',axisLabel:{color:'#94a3b8'}},{type:'value',name:'Accuracy',axisLabel:{color:'#94a3b8'},min:0,max:1}],series:[{name:'Completion RMSE',type:'bar',data:comparison.map(i=>i.metrics.completion_error_rmse),itemStyle:{color:'#60a5fa'}},{name:'High-risk Accuracy',type:'line',yAxisIndex:1,data:comparison.map(i=>i.metrics.future_high_risk_identification_accuracy),lineStyle:{color:'#34d399'},symbolSize:8}]});
      box.innerHTML=`<table><thead><tr><th>Method</th><th>RMSE</th><th>Coverage</th><th>Low SINR</th><th>Accuracy</th><th>Alerts</th></tr></thead><tbody>${comparison.map(i=>`<tr><td>${i.completion_method}</td><td>${formatNumber(i.metrics.completion_error_rmse,3)}</td><td>${formatPercent(i.metrics.coverage_rate)}</td><td>${formatPercent(i.metrics.low_sinr_link_ratio)}</td><td>${formatPercent(i.metrics.future_high_risk_identification_accuracy)}</td><td>${i.metrics.alert_count}</td></tr>`).join('')}</tbody></table>`
    }
    function renderTrendChart(){
      const replayPoints=state.currentReplay?.time_series||[];
      const points=replayPoints.length?replayPoints:state.liveTrend;
      if(!points.length){trendChart.clear();return}
      trendChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},legend:{textStyle:{color:'#94a3b8'}},xAxis:{type:'category',data:points.map(i=>(i.timestamp||'').slice(11,19)),axisLabel:{color:'#94a3b8'}},yAxis:[{type:'value',name:'SINR/Links',axisLabel:{color:'#94a3b8'}},{type:'value',name:'Alerts',axisLabel:{color:'#94a3b8'}}],series:[{name:replayPoints.length?'Avg SINR':'Live Avg SINR',type:'line',data:points.map(i=>i.average_sinr_db),lineStyle:{color:'#38bdf8'},symbol:'none'},{name:replayPoints.length?'High-risk Links':'Live High-risk Links',type:'line',data:points.map(i=>i.high_risk_link_count),lineStyle:{color:'#f87171'},symbol:'none'},{name:replayPoints.length?'Alerts':'Live Alerts',type:'bar',yAxisIndex:1,data:points.map(i=>i.alert_count),itemStyle:{color:'rgba(251,191,36,0.7)'}}]})
    }
    function setupReplay(){const slider=document.getElementById('replaySlider');const points=state.currentReplay?.time_series||[];slider.max=Math.max(points.length-1,0);slider.value=points.length?points.length-1:0;renderReplayPoint()}
    function renderReplayPoint(){const slider=document.getElementById('replaySlider');const points=state.currentReplay?.time_series||[];const index=Number(slider.value||0);document.getElementById('replayIndex').textContent=`${points.length?index+1:0} / ${points.length}`;const point=points[index];const stats=document.getElementById('replayStats');if(!point){stats.innerHTML='<div class="empty">暂无回放数据。</div>';return}stats.innerHTML=[`时间: ${point.timestamp.replace('T',' ').slice(0,19)}`,`可见链路: ${point.visible_link_count}`,`平均 SINR: ${formatNumber(point.average_sinr_db)} dB`,`高风险链路: ${point.high_risk_link_count}`,`累计告警: ${point.alert_count}`,`严重告警: ${point.severe_alert_count}`,state.currentReplay?.conclusion||''].map(i=>`<div>${i}</div>`).join('')}
    function spectrumFreqLabels(grid){return (grid?.freq_bins_hz||[]).map(f=>(f/1e9).toFixed(2))}
    function renderSpectrumChart(snapshot){
      const grid=snapshot?.spectrum_grid||{};const labels=spectrumFreqLabels(grid);const power=grid.power_dbm||[];const resources=snapshot?.spectrum_resources||{};const view=uiState.spectrumView;
      if(view==='occupancy'){
        const entries=Object.entries(resources.occupancy||{}).slice(0,28);
        spectrumChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},xAxis:{type:'category',data:entries.map(([band])=>band),axisLabel:{color:'#94a3b8',rotate:35,fontSize:10}},yAxis:{type:'value',axisLabel:{color:'#94a3b8'}},series:[{name:'Link count',type:'bar',data:entries.map(([,v])=>v.link_count||0),itemStyle:{color:'#38bdf8'}},{name:'Max risk',type:'line',data:entries.map(([,v])=>v.max_risk||0),lineStyle:{color:'#f87171'}}]},{notMerge:true});return
      }
      if(view==='conflict'){
        const conflicts=(resources.conflicts||resources.conflict_bins||[]).slice(0,20);
        spectrumChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},xAxis:{type:'category',data:conflicts.map((i,idx)=>i.link_id||i.left_link_id||i.jammer_id||`C${idx+1}`),axisLabel:{color:'#94a3b8',rotate:45,fontSize:9}},yAxis:{type:'value',min:0,max:100,axisLabel:{color:'#94a3b8'}},series:[{name:'Conflict risk',type:'bar',data:conflicts.map(i=>({value:i.risk_score||0,itemStyle:{color:(i.risk_score||0)>=60?'#f87171':'#fbbf24'}}))}]},{notMerge:true});return
      }
      if(view==='psd'){
        spectrumChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},xAxis:{type:'category',data:labels,axisLabel:{color:'#94a3b8',fontSize:10}},yAxis:{type:'value',name:'dBm',axisLabel:{color:'#94a3b8'}},series:[{name:'PSD',type:'line',smooth:true,data:power,symbol:'none',lineStyle:{color:'#22c55e'},areaStyle:{color:'rgba(34,197,94,0.12)'}}]},{notMerge:true});return
      }
      const timestamp=(snapshot?.timestamp||'当前').replace('T',' ').slice(11,19)||'当前';const data=power.map((value,index)=>[index,0,Number(value||0)]);const minPower=power.length?Math.min(...power):-120;const maxPower=power.length?Math.max(...power):-40;
      spectrumChart.setOption({backgroundColor:'transparent',grid:{left:8,right:14,top:28,bottom:52,containLabel:true},tooltip:{position:'top'},xAxis:{type:'category',data:labels,axisLabel:{color:'#94a3b8',fontSize:10}},yAxis:{type:'category',data:[timestamp],axisLabel:{color:'#94a3b8'}},visualMap:{min:minPower,max:maxPower,calculable:false,orient:'horizontal',left:'center',bottom:0,textStyle:{color:'#94a3b8'},inRange:{color:['#0f172a','#2563eb','#22c55e','#fbbf24','#ef4444']}},series:[{name:'当前频谱切片',type:'heatmap',data,emphasis:{itemStyle:{borderColor:'#fff',borderWidth:1}}}]},{notMerge:true})
    }
    function setSpectrumView(view){uiState.spectrumView=view;document.querySelectorAll('[data-spectrum-view]').forEach(item=>item.classList.toggle('active',item.dataset.spectrumView===view));renderSpectrumChart(state.currentSnapshot)}
    function renderLiveCharts(snapshot){
      if(!snapshot)return;renderSpectrumChart(snapshot);renderTrendChart();
      const links=(snapshot.links||[]).filter(i=>i.visible).slice(0,30);
      sinrChart.setOption({backgroundColor:'transparent',tooltip:{trigger:'axis'},xAxis:{type:'category',data:links.map(i=>i.link_id.slice(0,12)),axisLabel:{color:'#94a3b8',rotate:45,fontSize:9}},yAxis:{type:'value',axisLabel:{color:'#94a3b8'}},series:[{type:'bar',data:links.map(i=>({value:i.sinr_db,itemStyle:{color:i.sinr_db<10?'#f87171':'#34d399'}}))}]})
    }
    function timelineStep(){return Math.max(1,Math.min(3600,Number(document.getElementById('timelineStep')?.value||60)))}
    function formatDurationSec(seconds){const v=Math.max(0,Math.round(Number(seconds)||0));const h=Math.floor(v/3600);const m=Math.floor((v%3600)/60);const s=v%60;return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`}
    function updateTimelineBounds(durationSec){
      const maxS=Number.isFinite(durationSec)?Math.max(0,Math.round(durationSec)):3600;
      uiState.timeline.maxS=maxS;
      const range=document.getElementById('timelineRange');
      range.max=String(maxS);
      document.querySelectorAll('.timeline__ticks span').forEach((item,index)=>{
        item.textContent=formatDurationSec(maxS*index/4);
      });
      if(uiState.timeline.timeS>maxS)setTimelineUi(maxS,'已限制为场景配置时长');
    }
    function setTimelineUi(timeS,status){uiState.timeline.timeS=Math.max(0,Math.min(uiState.timeline.maxS,Number(timeS)||0));const range=document.getElementById('timelineRange');const clock=document.getElementById('timelineClock');const label=document.getElementById('timelineStatus');const play=document.getElementById('timelinePlayButton');if(range)range.value=String(Math.round(uiState.timeline.timeS));if(clock)clock.textContent=formatDurationSec(uiState.timeline.timeS);if(label)label.textContent=status||(uiState.timeline.playing?'实时态势':'前向推演已暂停');if(play)play.textContent=uiState.timeline.playing?'暂停':'实时'}
    function normalizeCompatSnapshot(payload){return {...payload,timestamp:payload.time_axis?.timestamp||payload.current_time||new Date().toISOString(),spectrum_grid:payload.spectrum||payload.spectrum_grid,jammers:payload.interference||payload.jammers||[],explanation:payload.explanation||'兼容快照已加载。'}}
    function renderLiveSnapshot(snapshot,positions=[],meta={}){state.currentSnapshot=snapshot;state.globalExplanation=snapshot.explanation||state.globalExplanation||'-';appendLiveTrend(snapshot);renderLiveCharts(snapshot);updateGlobe(positions);const visible=(snapshot.links||[]).filter(i=>i.visible);const highRisk=visible.filter(i=>HIGH_RISK.includes(i.risk_level));document.getElementById('liveScenarioName').textContent=meta.scenarioName||snapshot.scenario_id||'-';document.getElementById('liveTimestamp').textContent=(snapshot.timestamp||'-').slice(0,19).replace('T',' ');document.getElementById('liveVisibleLinks').textContent=visible.length;document.getElementById('liveHighRisk').textContent=highRisk.length;renderEnhancementPanels(snapshot);renderSelectedInfo()}
    async function loadTimelineSnapshot(timeS){const step=timelineStep();const safeTime=Math.max(0,Math.min(uiState.timeline.maxS,Math.round(Number(timeS)||0)));const params=new URLSearchParams({time_s:String(safeTime),step_s:String(step)});if(uiState.timeline.baseTime)params.set('base_time',uiState.timeline.baseTime);const payload=await api(`/snapshot?${params}`);const snap=normalizeCompatSnapshot(payload);renderLiveSnapshot(snap,payload.satellites||[],{scenarioName:payload.scenario_id});setTimelineUi(safeTime,`推演时刻 / 步长 ${step}s`);return payload}
    function previewTimeline(value){setTimelineUi(value,'预览推演时刻')}
    async function commitTimeline(value){uiState.timeline.playing=false;setTimelineUi(value,'正在计算目标时刻态势');try{await loadTimelineSnapshot(Number(value)||0)}catch(error){document.getElementById('timelineStatus').textContent='推演计算失败';document.getElementById('liveExplanation').textContent='指定时刻的态势推演失败。'}}
    async function jumpTimeline(direction){const next=uiState.timeline.timeS+(Number(direction)||0)*timelineStep();await commitTimeline(Math.max(0,Math.min(uiState.timeline.maxS,next)))}
    async function toggleTimelinePlay(){uiState.timeline.playing=!uiState.timeline.playing;setTimelineUi(uiState.timeline.timeS);if(uiState.timeline.playing){await refreshLiveView({realtime:true})}}
    function downloadJsonPayload(filename,payload){const blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=filename;a.click();URL.revokeObjectURL(url)}
    async function exportSituationJson(){const params=new URLSearchParams({time_s:String(Math.round(uiState.timeline.timeS)),step_s:String(timelineStep())});if(uiState.timeline.baseTime)params.set('base_time',uiState.timeline.baseTime);const payload=await api(`/snapshot?${params}`);downloadJsonPayload(`em-situation-snapshot-${Date.now()}.json`,payload)}
    async function exportBatchJson(){const step=timelineStep();const end=Math.max(step,Math.round(uiState.timeline.timeS)||3600);const payload=await api(`/api/v1/export/batch?start_sec=0&end_sec=${end}&step_sec=${step}`);downloadJsonPayload(`em-batch-${Date.now()}.json`,payload)}
    async function exportReportJson(){const payload=await api('/api/v1/export/report');downloadJsonPayload(`em-report-${Date.now()}.json`,payload)}
    function renderModeStatus(){
      const target=document.getElementById('modeStatus');
      const mode=state.scenarioMode;
      if(!target)return;
      if(!mode){target.textContent='\u6570\u636e\u672a\u77e5';target.title='\u6570\u636e\u6a21\u5f0f: \u672a\u77e5';return}
      const online=mode.mode==='online';
      const label=online?'在线轨道仿真':'仿真数据';
      const source=online?' | 轨道来自在线 TLE，链路、频谱与干扰由仿真模型计算':'';
      const scenario=mode.scenario_name||mode.scenario_id||mode.scenario_path||'-';
      target.textContent=label;
      target.title=`数据模式: ${label}${source} | 场景: ${scenario}`;
    }
    async function loadScenarioMode(){
      try{state.scenarioMode=await api('/api/v1/scenario/mode');renderModeStatus()}catch(error){document.getElementById('modeStatus').textContent='数据模式: 获取失败'}
    }
    async function setScenarioMode(mode){
      const labels={simulation:'仿真数据',online:'在线轨道仿真'};
      document.getElementById('liveExplanation').textContent=`正在切换到${labels[mode]||mode}...`;
      state.scenarioMode=await api('/api/v1/scenario/mode',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode})});
      renderModeStatus();
      await refreshLiveView({realtime:true})
    }
    async function refreshLiveView(options={}){
      try{
        const realtime=options.realtime!==false;
        const refreshSources=options.refreshSources===true;
        const currentQuery=`realtime=${realtime}&refresh_sources=${refreshSources}`;
        const positionsQuery=`realtime=${realtime}`;
        const snapshot=await api(`/api/v1/situational/current?${currentQuery}`);
        const [positions,alerts,scenario,dataSources,modeInfo]=await Promise.all([api(`/api/v1/constellation/positions?${positionsQuery}`),api('/api/v1/alerts?limit=12'),api('/api/v1/scenario/current').catch(()=>({})),api('/api/v1/scenario/data-sources').catch(()=>([])),api('/api/v1/scenario/mode').catch(()=>(null))]);
        if(modeInfo){state.scenarioMode=modeInfo;renderModeStatus()}
        updateTimelineBounds(scenario.simulation_duration_sec);
        const scenarioId=scenario.scenario_id||snapshot.scenario_id||null;
        if(uiState.timeline.playing||uiState.timeline.baseScenarioId!==scenarioId){uiState.timeline.baseTime=snapshot.timestamp||new Date().toISOString();uiState.timeline.baseScenarioId=scenarioId;setTimelineUi(0,'实时态势')}
        state.currentSnapshot=snapshot;state.globalExplanation=snapshot.explanation||'-';appendLiveTrend(snapshot,alerts.length);renderLiveCharts(snapshot);updateGlobe(positions);
        const visible=(snapshot.links||[]).filter(i=>i.visible);const highRisk=visible.filter(i=>HIGH_RISK.includes(i.risk_level));
        document.getElementById('liveScenarioName').textContent=scenario.name||snapshot.scenario_id||'-';
        document.getElementById('liveTimestamp').textContent=(snapshot.timestamp||'-').slice(0,19).replace('T',' ');
        document.getElementById('liveVisibleLinks').textContent=visible.length;
        document.getElementById('liveHighRisk').textContent=highRisk.length;
        document.getElementById('liveDataSources').innerHTML=(dataSources||[]).map(i=>`<div class="pill">${i.source_type} | ${i.cache_status} | ${i.data_version||'-'}</div>`).join('')||'<div class="empty">无外部数据源。</div>';
        document.getElementById('alertsList').innerHTML=alerts.length?alerts.map(a=>`<div class="alert-item">${a.alert_type} | ${a.risk_level} | ${(a.trace?.reason||'').slice(0,88)}</div>`).join(''):'<div class="empty">暂无告警。</div>';renderEnhancementPanels(snapshot)
      }catch(error){document.getElementById('liveExplanation').textContent='后端未启动或场景未加载。'}
    }
    function spectrumFilterParams(){
      const params=new URLSearchParams();
      const linkType=document.getElementById('spectrumFilterLinkType')?.value||'';
      const region=document.getElementById('spectrumFilterRegion')?.value||'';
      const freqMin=Number(document.getElementById('spectrumFilterFreqMin')?.value);
      const freqMax=Number(document.getElementById('spectrumFilterFreqMax')?.value);
      const riskMin=Number(document.getElementById('spectrumFilterRiskMin')?.value);
      if(linkType)params.set('link_type',linkType);
      if(region)params.set('region',region);
      if(Number.isFinite(freqMin))params.set('freq_min_hz',String(freqMin*1e9));
      if(Number.isFinite(freqMax))params.set('freq_max_hz',String(freqMax*1e9));
      if(Number.isFinite(riskMin))params.set('risk_min',String(riskMin));
      return params.toString()
    }
    function renderSpectrumResourcePanel(resources={},snapshot={},isFiltered=false){
      const summary=resources.summary||{};
      const conflicts=(resources.conflict_bins||resources.conflicts||[]).slice(0,8);
      const composite=resources.composite_interference||{};
      const dominantSources=composite.dominant_sources||[];
      const filteredCount=summary.filtered_allocation_count??summary.allocation_count??0;
      const filteredConflictCount=summary.filtered_conflict_count??summary.conflict_count??0;
      const isActive=isFiltered&&(summary.filtered_allocation_count!==undefined);
      const rows=[];
      if(isActive){
        const allocs=(resources.allocations||[]).slice(0,30);
        rows.push(`<span class="filter-badge">过滤生效</span> 链路 ${filteredCount} 条 / 冲突 ${filteredConflictCount} 项`);
        if(allocs.length>0){
          rows.push(`<div class="mini-title">过滤结果</div>`);
          allocs.forEach(a=>{
            rows.push(`<div class="alloc-row"><span>${a.link_id||'-'}</span><span>${a.link_type||'-'} | ${a.region||'-'} | ${formatValue(a.center_freq_hz?a.center_freq_hz/1e9:null,1,'GHz')} | 风险 ${formatNumber(a.risk_score,0)}</span></div>`);
          });
        }
        if(conflicts.length>0){
          rows.push(`<div class="mini-title">冲突 Top${Math.min(conflicts.length,5)}</div>`);
          conflicts.slice(0,5).forEach(i=>{
            rows.push(`<div class="conflict-row">${i.link_id||i.left_link_id||i.link_a||i.jammer_id||'-'} | ${i.conflict_type||i.relation||'-'} | 风险 ${formatNumber(i.risk_score,1)}</div>`);
          });
        }
        if(filteredCount===0)rows.push(`<div class="empty">当前过滤条件下无匹配链路。</div>`);
      }else{
        rows.push(
          `总分配 ${summary.allocation_count||0} 条 / 总冲突 ${summary.conflict_count||0} 项 / 高风险 ${summary.high_risk_conflict_count||0} 项`,
          `冲突类型 ${formatList(summary.conflict_types||resources.conflict_types)}`,
          ...(composite.active_source_count!==undefined?[`活跃干扰源 ${composite.active_source_count||0} 个 / 受扰链路 ${composite.affected_link_count||0} 条`]:[]),
          ...dominantSources.slice(0,3).map(i=>`主导干扰源 ${i.jammer_id||i.id||'-'} | ${i.mode||i.jamming_style||'-'} | 影响 ${i.affected_link_count||0} 条`),
          ...conflicts.slice(0,5).map(i=>`Top冲突 ${i.link_id||i.left_link_id||i.link_a||i.jammer_id||'-'} | ${i.conflict_type||i.relation||i.classification||'-'} | 风险 ${formatNumber(i.risk_score,1)}`)
        );
      }
      return rows.map(i=>`<div>${i}</div>`).join('')||'<div class="empty">暂无频谱资源。</div>'
    }
    function renderHeatmapPanel(heat={},resources={}){
      const summary=heat.summary||{};const topRegions=heat.top_regions||[];const cells=heat.cells||[];
      const riskReasons=resources.risk_explanations||heat.risk_explanations||[];
      const dominantSource=topRegions.find(i=>i.dominant_source_id)?.dominant_source_id||cells.find(i=>i.dominant_source_id)?.dominant_source_id||'-';
      const rows=[
        `REM方法 ${summary.rem_method||heat.method||'-'}`,
        `热点 ${summary.hotspot_count??summary.hot_cell_count??0} 个 / 最高风险 ${formatNumber(summary.max_risk||0,1)}`,
        `主导干扰模式 ${formatList(summary.dominant_interference_modes)}`,
        `主导干扰源 ${dominantSource}`,
        ...topRegions.slice(0,3).map(i=>`Top区域 ${i.region||i.id||'-'} | ${i.count??i.link_count??0} 条链路 | 风险 ${formatNumber(i.max_risk??i.risk_score,1)} | 置信度 ${formatValue(i.confidence,2)}`),
        ...cells.slice(0,2).map(i=>`热点格点 ${formatValue(i.dominant_frequency_hz?i.dominant_frequency_hz/1e9:null,2,' GHz')} | 不确定性 ${formatValue(i.uncertainty,2)} | 风险 ${formatNumber(i.risk_score??i.max_risk,1)}`),
        ...riskReasons.slice(0,3).map(i=>`风险溯源 ${i.link_id||'-'} | ${i.risk_level||'-'} | ${(i.reasons||[])[0]||'-'}`)
      ];
      return rows.map(i=>`<div>${i}</div>`).join('')||'<div class="empty">暂无热力数据。</div>'
    }
    function renderEnhancementPanels(snapshot,resourceOverride=null,isFiltered=false){
      const resources=snapshot?.spectrum_resources||{};
      const displayResources=resourceOverride||resources;
      const heat=snapshot?.situation_heatmap||{};
      const spectrumPanel=document.getElementById('spectrumResourcePanel');
      const heatmapPanel=document.getElementById('heatmapPanel');
      if(spectrumPanel)spectrumPanel.innerHTML=renderSpectrumResourcePanel(displayResources,snapshot,isFiltered);
      if(heatmapPanel)heatmapPanel.innerHTML=renderHeatmapPanel(heat,resources);
    }

    async function refreshEnhancementPanels(){
      const snapshot=await api('/api/v1/situational/current');
      const hasActiveFilters=spectrumFilterParams()!=='';
      if(hasActiveFilters){
        await applySpectrumResourceFilters();
      }else{
        renderEnhancementPanels(snapshot,null,false);
      }
    }
    async function applySpectrumResourceFilters(){
      const query=spectrumFilterParams();
      const resources=await api(`/api/v1/spectrum/resources${query?`?${query}`:''}`);
      const snapshot=state.currentSnapshot||await api('/api/v1/situational/current');
      renderEnhancementPanels(snapshot,resources,true);
    }
    function resetSpectrumResourceFilters(){
      const linkType=document.getElementById('spectrumFilterLinkType');
      const region=document.getElementById('spectrumFilterRegion');
      const freqMin=document.getElementById('spectrumFilterFreqMin');
      const freqMax=document.getElementById('spectrumFilterFreqMax');
      const riskMin=document.getElementById('spectrumFilterRiskMin');
      if(linkType)linkType.value='';
      if(region)region.value='';
      if(freqMin)freqMin.value='';
      if(freqMax)freqMax.value='';
      if(riskMin)riskMin.value='';
      refreshEnhancementPanels();
    }

    async function refreshAgentStatus(){
      const status=await api('/api/v1/agent/status');
      const badge=document.getElementById('agentModeBadge');
      if(badge){badge.className=`agent-mode-badge ${status.mode==='online'?'is-online':'is-offline'}`;badge.textContent=status.mode==='online'?`在线 · ${status.model}`:'本地规则模式';badge.title=status.security_note||'密钥仅由后端读取。'}
    }

    async function askAgentQuick(question){
      const input=document.getElementById('agentChatQuestion')||document.getElementById('agentQuestion');
      if(input)input.value=question;
      await askAgent();
    }
    async function askAgent(){
      const input=document.getElementById('agentChatQuestion')||document.getElementById('agentQuestion');
      const question=input?.value?.trim()||'';
      if(!question)return;
      const target=document.getElementById('agentAnswer');
      const requestHistory=uiState.agentHistory.slice(-8);
      uiState.agentHistory.push({role:'user',content:question});persistAgentHistory();renderAgentConversation();if(input)input.value='';
      setAgentBusy(true,'正在结合当前态势与对话上下文分析…');
      let result;
      try{result=await api('/api/v1/agent/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question,include_context:true,history:requestHistory})})}finally{setAgentBusy(false)}
      uiState.agentHistory.push({role:'assistant',content:result.answer||'暂时没有生成有效回答。'});persistAgentHistory();renderAgentConversation();
      if(target){
        const evidence=(result.evidence||[]).slice(0,4).map(i=>`${i.type||'证据'} ${i.link_id||i.id||''}: SINR ${formatNumber(i.sinr_db,1)} dB, 风险 ${i.risk_level||'-'}`);
        const rec=(result.recommendations||[]).map(i=>`建议：${typeof i==='string'?i:JSON.stringify(i)}`);
        const knowledge=(result.knowledge||[]).slice(0,4).map(i=>`${i.title||i.id||'知识规则'}：${i.summary||i.text||''}`);
        renderSafePanel(target,llmMeta(result,'态势问答'),[
          {title:'答案',content:result.answer||'-',subtle:false},{title:'证据',content:evidence.length?evidence:'暂无证据条目'},
          {title:'建议',content:rec.length?rec:'暂无建议'},{title:'知识规则',content:knowledge.length?knowledge:'暂无知识规则'},
          ...(result.warning?[{title:'降级说明',content:result.warning}]:[]),
        ],result);
      }
    }
    function statusLabel(result,defaultLabel='已完成'){
      if(!result)return defaultLabel;
      if(result.status_label)return result.status_label;
      const map={ok:'已完成',empty:'无高风险目标',inconclusive:'证据不足',valid:'校验通过',invalid:'校验未通过',unsupported:'不支持',compiled:'已编译'};
      return map[result.status]||result.status||defaultLabel;
    }
    function renderCognitiveResult(title,result){
      const target=document.getElementById('agentAnswer');
      if(!target)return;
      const contributions=(result.contributions||[]).slice(0,5);
      const topContribution=contributions[0];
      const targetLink=result.target||{};
      const isAttribution=result.method==='evidence_based_attribution';
      const targetInfo=targetLink.link_id
        ? `分析对象：${displayLinkId(targetLink.link_id)}${targetLink.risk_level_label?` · 风险 ${targetLink.risk_level_label}`:''}${targetLink.sinr_db!=null?` · SINR ${formatNumber(targetLink.sinr_db,2)} dB`:''}`
        : null;
      const statusNote=result.status_label?`状态：${result.status_label} ${result.status==='inconclusive'?'（反事实实验未得到稳定正向差值）':''}`:'';
      const conclusionParts=[statusNote,targetInfo].filter(Boolean);
      const primaryConclusion=isAttribution&&topContribution
        ? [...conclusionParts,`主要风险来源：${topContribution.label}`, `反事实 SINR 改善：${formatNumber(topContribution.delta_sinr_db,2)} dB`, `归因贡献度：${formatPercent(topContribution.contribution)}`].join('\n')
        : [...conclusionParts,result.answer||'-'].join('\n');
      const contributionLines=contributions.map((item,index)=>`${index+1}. ${item.label} · 贡献 ${formatPercent(item.contribution)} · ΔSINR ${formatNumber(item.delta_sinr_db,2)} dB`);
      const evidence=(result.evidence_chain||[]).slice(0,5).map(i=>{
        const parts=[i.type||'证据'];
        if(i.link_id||i.target?.link_id) parts.push(i.link_id||i.target.link_id);
        if(i.risk_level) parts.push(i.risk_level);
        if(i.reasons) parts.push(`原因: ${(Array.isArray(i.reasons)?i.reasons:[i.reasons]).join(', ')}`);
        return parts.join(' | ');
      });
      const recommendations=(result.recommendations||[]).slice(0,5).map(i=>typeof i==='string'?i:`${i.link_id||'-'} | ${i.current_risk_label||i.counterfactual_risk_label||'-'} | SINR ${formatNumber(i.current_sinr_db??i.counterfactual_sinr_db??i.delta_sinr_db,2)} dB`);
      const actions=(result.candidate_actions||[]).slice(0,5).map(i=>`${i.link_id||'-'} | ${i.type||'-'} | ΔSINR ${formatNumber(i.expected_sinr_delta_db,2)} dB | 风险下降 ${i.risk_reduction??'-'} | 置信度 ${formatNumber(i.confidence,2)}`);
      const pareto=(result.pareto_front||[]).slice(0,4).map(i=>`${i.link_id||'-'} / ${i.type||'-'} / ${i.expected_risk_label||i.expected_risk_level||'-'}`);
      const research=[result.method?`方法：${result.method}`:'',result.maturity?`成熟度：${result.maturity}`:'',result.method_used?`方法：${result.method_used}`:'',result.constraint_pass_rate!=null?`物理约束通过率：${formatNumber(result.constraint_pass_rate*100,1)}%`:'',result.physics_penalty!=null?`物理惩罚：${formatNumber(result.physics_penalty,3)}`:''].filter(Boolean);
      const knowledge=(result.knowledge||[]).slice(0,4).map(i=>`${i.title||i.id||i.source||'知识记录'}: ${(i.summary||i.rule||'').slice(0,120)}`);
      const guard=JSON.stringify(result.guardrails||{},null,0);
      renderSafePanel(target,llmMeta(result,title),[
        {title:'结论',content:primaryConclusion,subtle:false},
        ...(contributionLines.length?[{title:'贡献拆解',content:contributionLines}]:[]),
        {title:'证据',content:evidence.length?evidence:'暂无证据链'},
        {title:'建议 / 影响',content:recommendations.length?recommendations:'暂无建议或影响项'},
        {title:'科研验证',content:[...(research.length?research:['已生成候选动作和证据链']),'候选动作：',...(actions.length?actions:['暂无候选动作']),'Pareto 前沿：',...(pareto.length?pareto:['暂无 Pareto 前沿'])]},
        {title:'知识检索 / 护栏',content:[...(knowledge.length?knowledge:['暂无 RAG 记录']),guard]},
      ],result);
    }
    async function runCognitiveExplain(){
      const payload={link_id:state.selectedLinkId||undefined};
      const result=await api('/api/v1/cognitive/explain',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      renderCognitiveResult('认知解释',result);
    }
    async function runCognitiveWhatIf(){
      const payload={link_id:state.selectedLinkId||undefined,frequency_shift_hz:200000000};
      const result=await api('/api/v1/cognitive/what-if',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      renderCognitiveResult('反事实推演',result);
    }
    async function runCognitiveRecommend(){
      const payload={link_id:state.selectedLinkId||undefined};
      const result=await api('/api/v1/cognitive/recommend',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      renderCognitiveResult('决策建议',result);
    }
    async function runCausalReport(){
      setAgentBusy(true,'正在运行反事实实验并计算贡献度…');
      const payload={link_id:state.selectedLinkId||undefined,time_window_s:300,include_llm_narrative:true};
      try{const result=await api('/api/v1/llm/causal/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});renderCognitiveResult('证据归因',result)}finally{setAgentBusy(false)}
    }
    function renderScenarioDraftResult(result){
      const target=document.getElementById('agentAnswer');
      if(!target)return;
      const validation=result.validation||{};
      const draft=result.draft||{};
      const issues=(validation.issues||[]).map(i=>`${i.level||'-'} | ${i.path||'-'} | ${i.message||'-'}`);
      const jammers=(draft.jammers||[]).slice(0,4).map(i=>`${i.id} | ${i.jamming_style} | ${formatValue((i.center_freq_hz||0)/1e9,2,' GHz')} | ${formatValue(i.tx_power_dbm,1,' dBm')}`);
      const constellation=draft.constellation||{};
      renderSafePanel(target,llmMeta(result,'NL2Scene'),[
        {title:'草案摘要',content:result.answer||'-',subtle:false},
        {title:'星座 / 地面站 / 干扰',content:[`${constellation.planes||0} 面 x ${constellation.sats_per_plane||0} 星 | 高度 ${formatValue(constellation.altitude_km,1,' km')} | 倾角 ${formatValue(constellation.inclination_deg,1,'°')}`,`地面站 ${(draft.ground_stations||[]).length} 个 | 干扰源 ${(draft.jammers||[]).length} 个`,...(jammers.length?jammers:['暂无干扰源'])]},
        {title:'默认值 / 待确认',content:[`默认字段：${(validation.defaulted_fields||[]).join(', ')||'无'}`,...(validation.pending_confirmations||[])]},
        {title:'校验与护栏',content:[...(issues.length?issues:['暂无校验问题']),JSON.stringify(result.guardrails||{})]},
      ],result);
      uiState.pendingScenarioDraft=validation.ready_for_confirmation?{draft,provenance:{request_text:result.compilation?.request_text||'',llm_mode:result.mode,provider:result.provider,model:result.model,fallback_used:result.fallback_used}}:null;
      if(validation.ready_for_confirmation){
        const confirmation=document.createElement('div');confirmation.className='agent-scenario-confirmation';
        const copy=document.createElement('span');copy.textContent='草案校验通过。确认后将保存为新场景并替换当前仿真场景。';
        const button=document.createElement('button');button.type='button';button.className='agent-confirm-button';button.textContent='确认并加载场景';button.addEventListener('click',confirmScenarioDraft);
        confirmation.append(copy,button);target.appendChild(confirmation);
      }
    }
    async function confirmScenarioDraft(){
      const pending=uiState.pendingScenarioDraft;
      if(!pending)return;
      const accepted=window.confirm('确认加载此场景草案？当前仿真场景将被切换为该新场景。');
      if(!accepted)return;
      setAgentBusy(true,'正在保存已确认草案并加载仿真场景…');
      try{
        const result=await api('/api/v1/llm/scenario/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({draft:pending.draft,confirmed:true,provenance:pending.provenance})});
        uiState.pendingScenarioDraft=null;
        const target=document.getElementById('agentAnswer');
        renderSafePanel(target,'场景已确认并加载',[{title:'加载结果',content:[`场景：${result.name||result.scenario_id||'-'}`,`卫星数量：${result.satellite_count??'-'}`,`状态：${result.status||'ok'}`,`来源：已确认的 NL2Scene 草案`],subtle:false}]);
        await refreshLiveView({realtime:false});
      }finally{setAgentBusy(false)}
    }
    async function openScenarioLibrary(){
      setAgentCollapsed(false);
      const target=document.getElementById('agentAnswer');
      if(target){target.replaceChildren();const loading=document.createElement('div');loading.className='agent-loading';loading.textContent='正在读取可切换场景…';target.appendChild(loading)}
      const response=await api('/api/v1/scenarios/library');
      const items=response.items||[];
      renderSafePanel(target,`场景库 · 共 ${items.length} 个可选场景`,[{title:'说明',content:'仅展示系统场景和已确认草案；加载前会再次要求确认。'}]);
      const list=document.createElement('div');list.className='agent-scenario-library';
      items.forEach(item=>{
        const entry=document.createElement('section');entry.className=`agent-library-entry${item.is_current?' is-current':''}`;
        const heading=document.createElement('div');heading.className='agent-library-heading';
        const name=document.createElement('strong');name.textContent=item.name||item.scenario_id;
        const tag=document.createElement('span');tag.textContent=item.is_current?'当前场景':item.origin_label||item.source_label||'场景';heading.append(name,tag);
        const detail=document.createElement('small');
        const sources=item.civil_carrier_count!=null
          ? `通信载波 ${item.civil_carrier_count} · 频段 ${item.civil_band_count}`
          : `干扰源 ${item.jammer_count??'-'}`;
        detail.textContent=`卫星 ${item.satellite_count??'-'} · 地面站 ${item.ground_station_count??'-'} · ${sources}`;
        const origin=document.createElement('em');origin.textContent=item.request_text?`生成需求：${item.request_text}`:`来源：${item.generation_method==='system_preconfigured'?'系统预置场景':item.generation_method||'未知'}`;
        const button=document.createElement('button');button.type='button';button.className='agent-library-load';button.textContent=item.is_current?'正在使用':'加载此场景';button.disabled=Boolean(item.is_current);button.addEventListener('click',()=>loadScenarioLibraryItem(item));
        entry.append(heading,detail,origin,button);list.appendChild(entry);
      });
      if(!items.length){const empty=document.createElement('div');empty.className='agent-empty-state';empty.textContent='暂未发现可切换场景。';list.appendChild(empty)}
      target.appendChild(list);
    }
    async function loadScenarioLibraryItem(item){
      const accepted=window.confirm(`确认切换到“${item.name||item.scenario_id}”？当前仿真场景将被替换，但不会删除。`);
      if(!accepted)return;
      const target=document.getElementById('agentAnswer');
      if(target){target.replaceChildren();const loading=document.createElement('div');loading.className='agent-loading';loading.textContent='正在加载所选场景并刷新仿真…';target.appendChild(loading)}
      const result=await api('/api/v1/scenarios/library/load',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({library_key:item.library_key})});
      renderSafePanel(target,'场景已切换',[{title:'当前场景',content:[`名称：${result.name||result.scenario_id||'-'}`,`来源：${result.source==='generated'?'已确认草案':'系统场景'}`,`状态：${result.status||'ok'}`],subtle:false}]);
      await refreshLiveView({realtime:false});
    }
    async function draftScenarioFromText(){
      const prompt=document.getElementById('agentQuestion')?.value||'生成 50 颗卫星、1 个地面站、1 个 14GHz 同频干扰源的演示场景';
      const target=document.getElementById('agentAnswer');
      setAgentBusy(true,'正在解析参数、生成草案并执行物理校验…');
      try{const result=await api('/api/v1/llm/scenario/draft',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prompt,allow_online_llm:true})});renderScenarioDraftResult(result)}finally{setAgentBusy(false)}
    }
    async function runSmartReport(){
      setAgentBusy(true,'正在汇总风险、冲突、预测与归因证据…');
      const payload=state.selectedLinkId?{focus:'selected_link',link_id:state.selectedLinkId,include_llm_narrative:true}:{focus:'current_situation',include_llm_narrative:true};
      let result;
      try{result=await api('/api/v1/llm/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})}finally{setAgentBusy(false)}
      const target=document.getElementById('agentAnswer');
      if(!target)return;
      const report=result.report||{};
      const causal=result.causal||{};
      const sceneTime=report.scene_time||{};
      const riskSummary=report.risk_summary||{};
      const specConflicts=report.spectrum_conflicts||{};
      const attr=report.attribution||{};
      const predictionTrend=report.prediction_trend||[];

      const sceneLines=[sceneTime.scenario_id?`场景：${sceneTime.scenario_id}`:'',sceneTime.timestamp?`时间：${sceneTime.timestamp}`:''].filter(Boolean);
      const riskLines=[`可见链路：${riskSummary.visible_links??'-'}`, `高风险链路：${riskSummary.severe_risk_links??'-'}`, `频谱冲突数：${riskSummary.spectrum_conflicts??'-'}`, `平均 SINR：${formatNumber(riskSummary.average_sinr_db,2)} dB`];
      const scopeLines=riskSummary.analysis_scope_applied?[`分析范围：${JSON.stringify(riskSummary.analysis_scope||{})}`]:[];
      const affected=(report.affected_links||[]).slice(0,8).map(i=>`${i.link_id} | ${i.link_type||'-'} | 风险 ${i.risk_level} | SINR ${formatNumber(i.sinr_db,2)} dB | 容量 ${formatNumber(i.capacity_mbps,1)} Mbps`);
      const conflictItems=(specConflicts.top_items||[]).slice(0,6).map(i=>`${i.kind||i.conflict_type||i.type||'-'} | 风险 ${formatNumber((i.risk_score||0)*100,1)}% | ${i.left_link_id||''} ⇄ ${i.right_link_id||''}`);
      const attributionItems=(attr.contributions||[]).slice(0,4).map(i=>`${i.label}: 贡献 ${formatPercent(i.contribution)} / ΔSINR ${formatNumber(i.delta_sinr_db,2)} dB`);
      const trendLines=predictionTrend.slice(0,5).map(i=>`${i.horizon_sec||'-'} 秒后 → 均 SINR ${formatNumber(i.average_predicted_sinr_db,2)} dB · 高风险 ${i.predicted_high_risk_count??'-'} 条`);
      const claimLines=(report.claims||[]).slice(0,6).map(i=>`[${i.kind==='model_fact'?'模型事实':i.kind==='rule_inference'?'规则推断':'叙述'}] ${i.text}`);
      const limitLines=(report.limitations||[]).map(i=>`· ${i}`);

      renderSafePanel(target,llmMeta(result,'智能报告'),[
        {title:'摘要',content:result.answer||'-',subtle:false},
        {title:'场景 / 时间',content:sceneLines.length?sceneLines:'-'},
        {title:'风险概览',content:riskLines},
        ...(scopeLines.length?[{title:'分析范围',content:scopeLines}]:[]),
        {title:'重点链路',content:affected.length?affected:'暂无重点链路'},
        {title:'频谱冲突',content:conflictItems.length?conflictItems:'暂无频谱冲突条目'},
        {title:'证据归因',content:[`目标：${attr.target?.link_id||causal.target?.link_id||'自动选择'} | 状态：${attr.status||causal.status||'-'} | 方法：${attr.method||causal.method||'-'}`,...(attributionItems.length?attributionItems:['暂无可用归因'])]},
        {title:'预测趋势',content:trendLines.length?trendLines:'暂无预测趋势数据'},
        {title:'声明与溯源',content:claimLines.length?claimLines:'暂无声明条目'},
        {title:'限制 / 护栏',content:[...(limitLines.length?limitLines:['报告由确定性引擎生成，LLM 仅负责文字叙述。']),JSON.stringify(result.guardrails||{})]},
      ],result);
    }
    function setAgentBusy(busy,message='AI 正在处理…'){
      const button=document.getElementById('agentRunButton');const output=document.getElementById('agentAnswer');
      if(button){button.disabled=busy;button.classList.toggle('is-loading',busy);button.textContent=busy?'处理中…':(LLM_WORKFLOWS[uiState.llmWorkflow]?.action||'开始')}
      if(busy&&output){output.replaceChildren();const loading=document.createElement('div');loading.className='agent-loading';loading.textContent=message;output.appendChild(loading)}
    }
    function updateAgentContext(){
      const hint=document.getElementById('agentContextHint');if(!hint)return;
      const workflow=uiState.llmWorkflow;
      if(workflow==='scenario'){hint.textContent='不会直接加载场景；校验通过后仍需人工确认。';return}
      if(workflow==='attribution'){
        if(state.selectedLinkId){
          hint.textContent=`分析对象：${displayLinkId(state.selectedLinkId)}。`;
        }else{
          hint.textContent='尚未选择链路（点击 3D 地球上的连线或右侧链路行），将自动分析当前最高风险链路。';
        }
        return
      }
      hint.textContent=state.selectedLinkId?`将生成 ${displayLinkId(state.selectedLinkId)} 的链路简报。`:'将生成当前场景的全局态势简报。';
    }
    function setLlmWorkflow(workflow){
      if(!LLM_WORKFLOWS[workflow])return;uiState.llmWorkflow=workflow;const config=LLM_WORKFLOWS[workflow];
      document.querySelectorAll('.agent-workflow-card').forEach(item=>{const active=item.dataset.workflow===workflow;item.classList.toggle('active',active);item.setAttribute('aria-pressed',String(active))});
      const inputShell=document.getElementById('agentInputShell');const label=document.getElementById('agentPromptLabel');const input=document.getElementById('agentQuestion');const action=document.getElementById('agentRunButton');
      if(inputShell)inputShell.hidden=workflow!=='scenario';if(label)label.textContent=config.label||'';if(input&&workflow==='scenario'&&!input.value.trim())input.value=config.sample;if(action)action.textContent=config.action;
      updateAgentContext();
    }
    function runSelectedLlmWorkflow(){if(uiState.llmWorkflow==='scenario')return draftScenarioFromText();if(uiState.llmWorkflow==='attribution')return runCausalReport();return runSmartReport()}
    function fillAgentExample(){const input=document.getElementById('agentQuestion');if(input){input.value=LLM_WORKFLOWS.scenario.sample;input.focus()}}
    function setAgentCollapsed(collapsed){
      const root=document.querySelector('.agent-floating-root');const card=document.querySelector('.agent-card.llm-assistant');
      const launcher=document.getElementById('agentLauncher');const button=document.getElementById('agentCollapseButton');
      uiState.agentCollapsed=Boolean(collapsed);
      if(root)root.classList.toggle('is-open',!uiState.agentCollapsed);
      if(card)card.setAttribute('aria-hidden',String(uiState.agentCollapsed));
      if(launcher){launcher.setAttribute('aria-expanded',String(!uiState.agentCollapsed));launcher.setAttribute('aria-label',uiState.agentCollapsed?'展开 AI 助手':'收起 AI 助手');}
      if(button){button.textContent='收起';button.setAttribute('aria-label','收起 AI 助手');}
    }
    function toggleAgentCollapsed(){setAgentCollapsed(!uiState.agentCollapsed)}
    function toggleAgentMaximized(){
      const card=document.querySelector('.agent-card.llm-assistant');const button=document.getElementById('agentExpandButton');
      if(!card)return;const maximized=card.classList.toggle('is-maximized');
      if(button){button.textContent=maximized?'还原':'放大';button.setAttribute('aria-pressed',String(maximized));button.setAttribute('aria-label',maximized?'还原 AI 助手面板大小':'放大 AI 助手面板');}
    }
    function optionalNumber(id, scale=1){const raw=document.getElementById(id)?.value?.trim();if(!raw)return null;const n=Number(raw);return Number.isFinite(n)?n*scale:null}
    function setPanelHtml(id, html){const target=document.getElementById(id);if(target)target.innerHTML=html}
    async function refreshInterOpsPanels(){
      const [orbit, feedback]=await Promise.all([api('/api/v1/orbit/catalog').catch(()=>null),api('/api/v1/feedback/list?limit=3').catch(()=>null)]);
      if(orbit){
        setPanelHtml('orbitCatalogPanel',[`来源 ${orbit.orbit_source?.type||'-'} | 卫星 ${orbit.satellite_count||0}`,`TLE ${orbit.tle_catalog?.count||0} / 轨道元素 ${orbit.orbital_elements_catalog?.count||0}`,...(orbit.satellites||[]).slice(0,3).map(i=>`${i.id} | plane ${i.orbit_plane}`)].map(i=>`<div>${i}</div>`).join(''));
      }
      if(feedback){
        setPanelHtml('referenceFeedbackPanel',[`反馈样本 ${feedback.count||0} 条`,...(feedback.samples||[]).slice(0,3).map(i=>`${i.entity_id} | ${i.label} | ${(i.notes||'').slice(0,32)}`)].map(i=>`<div>${i}</div>`).join(''));
      }
    }
    async function generateConstellationFromUi(){
      const payload={satellite_count:Number(document.getElementById('genSatelliteCount')?.value||50),planes:Number(document.getElementById('genPlanes')?.value||5),altitude_km:Number(document.getElementById('genAltitude')?.value||550),inclination_deg:Number(document.getElementById('genInclination')?.value||53)};
      const result=await api('/api/v1/generate_constellation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      setPanelHtml('orbitCatalogPanel',`<div>已生成 ${result.satellite_count} 星</div><div>${result.scenario_id}</div>`);
      await refreshLiveView({realtime:false});
      await refreshInterOpsPanels();
    }
    async function loadDemoOrbitElements(){
      const payload={orbital_elements:[{id:'demo_orb_001',altitude_km:600,inclination_deg:55,raan_deg:10,mean_anomaly_deg:20},{id:'demo_orb_002',altitude_km:600,inclination_deg:55,raan_deg:50,mean_anomaly_deg:160}]};
      const result=await api('/api/v1/orbit/load',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      setPanelHtml('orbitCatalogPanel',`<div>已加载轨道元素 ${result.satellite_count} 星</div><div>${result.scenario_id}</div>`);
      await refreshLiveView({realtime:false});
      await refreshInterOpsPanels();
    }
    async function applyAnalysisScopeFromUi(){
      const bounds=(document.getElementById('scopeBounds')?.value||'').split(',').map(v=>Number(v.trim()));
      const payload={region:document.getElementById('scopeRegion')?.value||'global'};
      const min=optionalNumber('scopeFreqMin',1e9);const max=optionalNumber('scopeFreqMax',1e9);
      if(min!==null)payload.freq_min_hz=min;if(max!==null)payload.freq_max_hz=max;
      if(bounds.length===4&&bounds.every(Number.isFinite)){payload.lat_min=bounds[0];payload.lat_max=bounds[1];payload.lon_min=bounds[2];payload.lon_max=bounds[3]}
      const result=await api('/api/v1/analysis/scope',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const kpi=result.snapshot?.kpi||{};
      setPanelHtml('scopeResultPanel',`<div>已应用 ${result.analysis_scope.region}</div><div>链路 ${kpi.link_total||0} / 可见 ${kpi.visible_links||0}</div>`);
      state.currentSnapshot=result.snapshot;renderLiveCharts(result.snapshot);renderEnhancementPanels(result.snapshot);
    }
    async function loadItuReferences(){
      const refs=await api('/api/v1/get_itu_references');
      const names=Object.keys(refs.standards||{}).slice(0,8);
      setPanelHtml('referenceFeedbackPanel',[`标准 ${Object.keys(refs.standards||{}).length} 项`,...names].map(i=>`<div>${i}</div>`).join(''));
    }
    async function submitFeedbackFromUi(){
      const selected=state.selectedLinkId||'global';
      const result=await api('/api/v1/feedback/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({entity_type:state.selectedLinkId?'link':'snapshot',entity_id:selected,label:'reviewed',notes:document.getElementById('feedbackNotes')?.value||''})});
      setPanelHtml('referenceFeedbackPanel',`<div>反馈已提交</div><div>样本数 ${result.feedback_samples}</div>`);
    }
    async function refreshFeedbackList(){
      const feedback=await api('/api/v1/feedback/list?limit=5');
      setPanelHtml('referenceFeedbackPanel',[`反馈样本 ${feedback.count||0} 条`,...(feedback.samples||[]).map(i=>`${i.entity_id} | ${i.label} | ${(i.notes||'').slice(0,36)}`)].map(i=>`<div>${i}</div>`).join(''));
    }
    async function stepLive(){await api('/api/v1/simulation/step',{method:'POST'});await refreshLiveView({realtime:false})}
    async function runLivePrediction(){const r=await api('/api/v1/situational/predict',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({horizon_sec:300})});const top=(r.high_risk_links||[]).slice(0,3).map(i=>i.link_id).join(', ');document.getElementById('liveExplanation').textContent=`预测完成，置信度 ${r.overall_confidence}，高风险链路 ${top||'无'}`}
    async function runLiveCompletion(){const r=await api('/api/v1/situational/complete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({observation_rate:0.25,method:'auto'})});renderLiveCharts(r);document.getElementById('liveExplanation').textContent=`补全完成，方法 ${r.spectrum_grid?.completion_method||'-'}`}
    async function createAndRunExperiment(){
      const methods=Array.from(document.querySelectorAll('.checkbox-item input:checked')).map(i=>i.value);
      const payload={name:`validation_${new Date().toISOString().slice(0,19)}`,scenario_paths:parseCsvStrings(document.getElementById('scenarioPaths').value),observation_rates:parseCsvNumbers(document.getElementById('observationRates').value),prediction_horizons_sec:parseCsvNumbers(document.getElementById('predictionHorizons').value),completion_methods:methods,prediction_method:'orbit_extrapolation+historical_trend',simulation_steps:Number(document.getElementById('simulationSteps').value||12),step_delta_sec:Number(document.getElementById('stepDeltaSec').value||5),export_formats:parseCsvStrings(document.getElementById('exportFormats').value),notes:document.getElementById('experimentNotes').value};
      const created=await api('/api/v1/experiments',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      state.currentExperiment=created;renderExperimentSummary();document.getElementById('summaryText').textContent='实验已创建，正在运行。';
      const finished=await api(`/api/v1/experiments/${created.experiment_id}/run`,{method:'POST'});state.currentExperiment=finished;await loadExperiments(finished.experiment_id)
    }
    async function exportCurrentExperiment(format){if(!state.currentExperiment)return;const p=await api(`/api/v1/experiments/${state.currentExperiment.experiment_id}/export?format=${format}`,{method:'POST'});window.open(API_BASE_URL+p.download_path,'_blank');await loadExperiments(state.currentExperiment.experiment_id)}
    function resetExperimentView(summaryText){
      state.currentExperiment=null;state.currentCase=null;state.currentReplay=null;
      document.getElementById('summaryText').textContent=summaryText;
      document.getElementById('summaryStats').innerHTML='';
      document.getElementById('dataSources').innerHTML='';
      document.getElementById('caseList').innerHTML='';
      document.getElementById('comparisonTable').innerHTML='<div class="empty">暂无对比结果</div>';
      comparisonChart.clear();trendChart.clear();const casePager=document.getElementById('casePager');if(casePager)casePager.innerHTML=''
    }
    async function deleteCurrentExperiment(){
      if(!state.currentExperiment){window.alert('请先选择要删除的实验记录。');return}
      const ok=window.confirm(`确认删除实验 ${state.currentExperiment.experiment_id} 吗？相关结果文件也会一并删除。`);
      if(!ok)return;
      await api(`/api/v1/experiments/${state.currentExperiment.experiment_id}`,{method:'DELETE'});
      resetExperimentView('当前实验已删除。');
      await loadExperiments()
    }
    async function clearAllExperiments(){
      const ok=window.confirm('确认清空全部实验记录吗？该操作会删除所有已保存的实验结果。');
      if(!ok)return;
      await api('/api/v1/experiments',{method:'DELETE'});
      resetExperimentView('实验记录已全部清空。');
      await loadExperiments()
    }
function initResizableLayout(){
  const settle=()=>{resizeCharts();state.viewer?.resize?.();state.viewer?.scene?.requestRender?.()};
  if('ResizeObserver' in window){
    const panelObserver=new ResizeObserver(()=>settle());
    document.querySelectorAll('.panel').forEach(item=>panelObserver.observe(item));
  }
}
function organizeLlmPilotActions(){
  const card=document.querySelector('.agent-card');
  if(!card||card.classList.contains('llm-assistant'))return;
  card.classList.add('llm-assistant');
  const floatingRoot=document.createElement('div');floatingRoot.className='agent-floating-root';
  const launcher=document.createElement('button');launcher.id='agentLauncher';launcher.className='agent-launcher';launcher.type='button';launcher.setAttribute('aria-controls','aiAgentPanel');launcher.title='打开 AI 助手';launcher.addEventListener('click',toggleAgentCollapsed);
  const robot=document.createElement('span');robot.className='agent-launcher-icon';robot.setAttribute('aria-hidden','true');robot.textContent='🤖';
  const launcherText=document.createElement('span');launcherText.className='agent-launcher-text';launcherText.textContent='AI 助手';launcher.append(robot,launcherText);
  card.id='aiAgentPanel';floatingRoot.append(launcher,card);document.body.appendChild(floatingRoot);
  card.replaceChildren();

  const hero=document.createElement('div');hero.className='agent-hero';
  const heading=document.createElement('div');heading.className='agent-heading';
  const kicker=document.createElement('div');kicker.className='agent-kicker';kicker.textContent='EM INTELLIGENCE';
  const title=document.createElement('h2');title.textContent='电磁态势 AI Agent';
  const summary=document.createElement('p');summary.textContent='对话解释与专业工作流共享当前仿真证据。';
  heading.append(kicker,title,summary);
  const badge=document.createElement('button');badge.id='agentModeBadge';badge.className='agent-mode-badge';badge.type='button';badge.textContent='正在连接';badge.addEventListener('click',refreshAgentStatus);
  const heroActions=document.createElement('div');heroActions.className='agent-hero-actions';
  const collapseButton=document.createElement('button');collapseButton.id='agentCollapseButton';collapseButton.className='agent-collapse-button';collapseButton.type='button';collapseButton.addEventListener('click',toggleAgentCollapsed);
  const expandButton=document.createElement('button');expandButton.id='agentExpandButton';expandButton.className='agent-expand-button';expandButton.type='button';expandButton.textContent='放大';expandButton.setAttribute('aria-label','放大 AI 助手面板');expandButton.setAttribute('aria-pressed','false');expandButton.addEventListener('click',toggleAgentMaximized);
  const libraryButton=document.createElement('button');libraryButton.type='button';libraryButton.className='agent-library-button';libraryButton.textContent='场景库';libraryButton.addEventListener('click',openScenarioLibrary);
  heroActions.append(libraryButton,badge,expandButton,collapseButton);hero.append(heading,heroActions);card.appendChild(hero);

  const conversationHeader=document.createElement('div');conversationHeader.className='agent-conversation-header';
  const conversationTitle=document.createElement('strong');conversationTitle.textContent='连续对话';
  const memoryActions=document.createElement('div');memoryActions.className='agent-memory-actions';
  const memoryHint=document.createElement('span');memoryHint.textContent='记忆最近 12 条';
  const clearMemory=document.createElement('button');clearMemory.type='button';clearMemory.textContent='清空';clearMemory.addEventListener('click',clearAgentMemory);
  memoryActions.append(memoryHint,clearMemory);conversationHeader.append(conversationTitle,memoryActions);card.appendChild(conversationHeader);
  const conversation=document.createElement('div');conversation.id='agentConversation';conversation.className='agent-conversation';card.appendChild(conversation);
  const quick=document.createElement('div');quick.className='agent-quick-prompts';
  [['风险原因','为什么当前链路风险升高？'],['预测趋势','请解释未来30/60/300秒预测趋势'],['冲突建议','请给出频谱冲突处置建议']].forEach(([text,prompt])=>{const button=document.createElement('button');button.type='button';button.textContent=text;button.addEventListener('click',()=>askAgentQuick(prompt));quick.appendChild(button)});card.appendChild(quick);
  const chatComposer=document.createElement('form');chatComposer.className='agent-chat-composer';chatComposer.addEventListener('submit',event=>{event.preventDefault();askAgent()});
  const chatInput=document.createElement('textarea');chatInput.id='agentChatQuestion';chatInput.rows=2;chatInput.placeholder='结合当前态势提问，支持连续追问…';chatInput.addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();askAgent()}});
  const chatSend=document.createElement('button');chatSend.id='agentChatSend';chatSend.type='submit';chatSend.className='agent-chat-send';chatSend.textContent='发送';chatComposer.append(chatInput,chatSend);card.appendChild(chatComposer);

  const divider=document.createElement('div');divider.className='agent-section-divider';const dividerText=document.createElement('span');dividerText.textContent='专业工作流';divider.appendChild(dividerText);card.appendChild(divider);

  const workflowGrid=document.createElement('div');workflowGrid.className='agent-workflow-grid';
  Object.entries(LLM_WORKFLOWS).forEach(([key,item])=>{
    const button=document.createElement('button');button.type='button';button.className='agent-workflow-card';button.dataset.workflow=key;button.setAttribute('aria-pressed','false');button.addEventListener('click',()=>setLlmWorkflow(key));
    const index=document.createElement('span');index.className='agent-workflow-index';index.textContent=item.index;
    const copy=document.createElement('span');copy.className='agent-workflow-copy';
    const name=document.createElement('strong');name.textContent=item.title;const description=document.createElement('small');description.textContent=item.description;
    copy.append(name,description);button.append(index,copy);workflowGrid.appendChild(button);
  });
  card.appendChild(workflowGrid);

  const context=document.createElement('div');context.id='agentContextHint';context.className='agent-context-hint';card.appendChild(context);
  const inputShell=document.createElement('div');inputShell.id='agentInputShell';inputShell.className='agent-input-shell';
  const labelRow=document.createElement('div');labelRow.className='agent-input-label';
  const label=document.createElement('label');label.id='agentPromptLabel';label.setAttribute('for','agentQuestion');
  const example=document.createElement('button');example.type='button';example.className='agent-example-button';example.textContent='填入示例';example.addEventListener('click',fillAgentExample);labelRow.append(label,example);
  const textarea=document.createElement('textarea');textarea.id='agentQuestion';textarea.rows=3;textarea.value=LLM_WORKFLOWS.scenario.sample;
  inputShell.append(labelRow,textarea);card.appendChild(inputShell);

  const runButton=document.createElement('button');runButton.id='agentRunButton';runButton.type='button';runButton.className='agent-primary-action';runButton.addEventListener('click',runSelectedLlmWorkflow);card.appendChild(runButton);

  const details=document.createElement('details');details.className='agent-more-tools';
  const detailsTitle=document.createElement('summary');detailsTitle.textContent='确定性分析工具（认知解释、反事实推演、决策建议）';
  detailsTitle.className='agent-more-title';
  const toolRow=document.createElement('div');toolRow.className='agent-tool-row';
  [['认知解释',runCognitiveExplain],['What-if 推演',runCognitiveWhatIf],['决策建议',runCognitiveRecommend]].forEach(([text,handler])=>{const button=document.createElement('button');button.type='button';button.textContent=text;button.addEventListener('click',handler);toolRow.appendChild(button)});
  details.append(detailsTitle,toolRow);card.appendChild(details);

  const resultHeader=document.createElement('div');resultHeader.className='agent-output-heading';
  const resultTitle=document.createElement('strong');resultTitle.textContent='分析结果';const resultHint=document.createElement('span');resultHint.textContent='结果会区分事实、推断与建议';resultHeader.append(resultTitle,resultHint);
  const answer=document.createElement('div');answer.id='agentAnswer';answer.className='agent-result-panel';
  const empty=document.createElement('div');empty.className='agent-empty-state';empty.textContent='选择上方任务开始分析。';answer.appendChild(empty);card.append(resultHeader,answer);
  setLlmWorkflow('scenario');
  renderAgentConversation();
  setAgentCollapsed(uiState.agentCollapsed);
}
function exposeDashboardActions(){
  Object.assign(window,{
    setScenarioMode,
    refreshLiveView,
    stepLive,
    runLivePrediction,
    runLiveCompletion,
    createAndRunExperiment,
    loadExperiments,
    deleteCurrentExperiment,
    clearAllExperiments,
    exportCurrentExperiment,
    selectExperiment,
    selectCase,
    renderReplayPoint,
    setListPage,
    refreshEnhancementPanels,
    applySpectrumResourceFilters,
    resetSpectrumResourceFilters,
    setSpectrumView,
    askAgent,
    askAgentQuick,
    refreshAgentStatus,
    runCognitiveExplain,
    runCognitiveWhatIf,
    runCognitiveRecommend,
    runCausalReport,
    draftScenarioFromText,
    runSmartReport,
    setLlmWorkflow,
    runSelectedLlmWorkflow,
    fillAgentExample,
    toggleAgentCollapsed,
    refreshInterOpsPanels,
    generateConstellationFromUi,
    loadDemoOrbitElements,
    applyAnalysisScopeFromUi,
    loadItuReferences,
    submitFeedbackFromUi,
    refreshFeedbackList,
    previewTimeline,
    commitTimeline,
    jumpTimeline,
    toggleTimelinePlay,
    exportSituationJson,
    exportBatchJson,
    exportReportJson
  });
}

export function initDashboardPage(){
  exposeDashboardActions();
  initPageTabs();
  initResizableLayout();
  organizeLlmPilotActions();
  document.addEventListener('click',event=>{const row=event.target.closest?.('.link-row[data-link-id]');if(!row)return;selectLink(row.dataset.linkId)});
  window.addEventListener('resize',resizeCharts);
  initViewer();
  loadExperiments();
  loadScenarioMode();
  refreshLiveView({realtime:true});
  refreshInterOpsPanels();
  refreshAgentStatus();
  setInterval(()=>{ if(uiState.timeline.playing) refreshLiveView({realtime:true}) },12000);
}



