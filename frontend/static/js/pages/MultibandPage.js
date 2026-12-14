import { colors, fmt, baseline, decline, spectrumChart, spectrumExtent, trendChart }
  from '../components/multibandCharts.js';

const $ = id => document.getElementById('mb-' + id);
const v2 = '/api/v2/research/coexistence';
const statuses = {valid:'正常接收', target_not_visible:'目标不可见', no_desired_power:'无有效信号', missing_data:'数据缺失'};
const dbm = mw => mw > 0 ? (10*Math.log10(mw)).toFixed(3) : '—';
const band = id => id === 'upper' ? '高频段' : id === 'lower' ? '低频段' : id;
const carrier = id => /^system_[a-z]$/.test(id) ? '系统 ' + id.slice(-1).toUpperCase() : id;
const fixed = (v, digits=4) => v == null ? '—' : v.toFixed(digits);
const mhz = hz => fmt(hz / 1e6);
let report, fileStudy, rows, receiver, palette, extent, timer, busy=false;
let zoom=false, diff=false;

function element(tag, text, name) {
  const node=document.createElement(tag);
  if (text!=null) node.textContent=text;
  if (name) node.className=name;
  return node;
}

function key(text, color) {
  const label=element('span',text,'mb-key');
  label.style.setProperty('--key',color);
  return label;
}

function table(container, headings) {
  const grid=element('table');
  const head=grid.createTHead().insertRow();
  for (const title of headings) head.append(element('th',title));
  container.replaceChildren(grid);
  return grid.createTBody();
}

function renderSources(sample) {
  const box=$('sources');
  const total=sample.interference_mw;
  const sources=Object.entries(sample.by_emission_mw || {}).sort((a,b)=>b[1]-a[1]);
  box.replaceChildren();
  if (!(total>0)) {
    box.append(element('p',total===0?'当前无其他载波功率通过接收机':statuses[sample.status],'mb-empty'));
    return;
  }
  const ring=element('div',null,'mb-ring');
  const center=element('div');
  center.append(element('b',(100*sources[0][1]/total).toFixed(2)+'%'),element('span','最大贡献占比'));
  ring.append(center);
  const stops=[];
  let offset=0;
  box.append(ring);
  for (const [id,power] of sources) {
    const percent=100*power/total;
    if (power>0) stops.push(palette.get(id)+' '+offset+'% '+(offset+percent)+'%');
    offset+=percent;
    const item=element('div',null,'mb-source-row');
    const level=power>0 ? dbm(power)+' dBm' : sample.visible_emission_ids.includes(id)?'无耦合':'不可见';
    item.append(key(carrier(id),palette.get(id)),element('span',level),element('b',percent.toFixed(2)+'%'));
    box.append(item);
  }
  ring.style.background='conic-gradient('+stops.join(',')+')';
}

function renderMatrix(sample) {
  const matrix=sample.band_matrix_mw;
  const box=$('matrix');
  if (!matrix || !Object.keys(matrix).length) {
    box.replaceChildren(element('p',matrix?'无其他发射载波':statuses[sample.status],'mb-empty'));
    return;
  }
  const body=table(box,['源 ↓ / 目标 →',band(sample.receiver_band)]);
  for (const [id,targets] of Object.entries(matrix)) {
    const row=body.insertRow();
    row.append(element('th',band(id)));
    const cell=row.insertCell();
    const mw=targets[sample.receiver_band];
    const share=sample.interference_mw>0 ? mw/sample.interference_mw : null;
    cell.textContent=mw>0 ? dbm(mw) : '0 mW';
    if (share!=null) {
      cell.style.background='rgba(33,154,155,'+(.12+.58*share)+')';
      cell.append(element('small',(share*100).toFixed(2)+'%'));
    }
  }
}

function renderDetails(sample) {
  const panel=$('detail');
  if (!sample.contributions.length) {
    panel.replaceChildren(element('p',sample.status==='valid'?'当前无正功率贡献':statuses[sample.status],'mb-note'));
    return;
  }
  const body=table(panel,['发射载波','频段方向','发射成分','接收区域','耦合区间 (MHz)','宽度 (MHz)','功率 (dBm)']);
  for (const part of sample.contributions) {
    const row=body.insertRow();
    row.insertCell().append(key(carrier(part.emission_id),palette.get(part.emission_id)));
    for (const value of [
      band(part.source_band)+' → '+band(part.receiver_band),part.component==='main'?'主信道':'谱肩',
      part.region==='passband'?'主通带':'通带外响应',mhz(part.low_hz)+' – '+mhz(part.high_hz),
      mhz(part.high_hz-part.low_hz),dbm(part.power_mw),
    ]) row.insertCell().textContent=value;
  }
}

function charts() {
  if (!rows || document.getElementById('multiband').hidden || $('output').hidden) return;
  const i=Number($('time').value);
  spectrumChart($('spectrum'), rows[i],receiver,extent,palette,zoom);
  trendChart($('trend'),rows,i,report.study.step_sec,diff,seek);
}

function render() {
  const i=Number($('time').value), sample=rows[i], step=report.study.step_sec;
  const clean=baseline(sample), drop=decline(sample);
  $('elapsed').textContent=i*step+' / '+(rows.length-1)*step+' s';
  $('prev').disabled=i===0;
  $('next').disabled=i===rows.length-1;
  $('play').disabled=rows.length===1;
  $('state').textContent=statuses[sample.status];
  $('clock').textContent=new Date(sample.timestamp).toISOString().slice(11,19)+' UTC';
  $('power').textContent=sample.interference_mw===0?'0 mW':dbm(sample.interference_mw);
  $('count').textContent=sample.interference_mw==null?'未计算干扰':Object.values(sample.by_emission_mw).filter(n=>n>0).length+' 个贡献载波';
  $('quality').textContent=fixed(sample.sinr_db);
  $('clean').textContent=clean==null?'基准缺失':'无干扰基准 '+fixed(clean)+' dB';
  $('drop').textContent=fixed(drop,5);
  $('readout').textContent=clean==null ? statuses[sample.status]+'，此时不计算 SINR。'
    : '基准 '+fixed(clean,6)+' dB  ·  共存 '+fixed(sample.sinr_db,6)+' dB  ·  下降 '+fixed(drop,6)+' dB';
  $('lines').replaceChildren(...(diff?[key('下降量',colors[1])]:[key('无干扰基准 · 虚线',colors[1]),key('共存 SINR',colors[0])]));
  $('band').textContent='接收通带 '+mhz(receiver.center_hz-receiver.bandwidth_hz/2)+'–'+mhz(receiver.center_hz+receiver.bandwidth_hz/2)
    +' MHz  ·  等效噪声带宽 '+mhz(sample.equivalent_bandwidth_hz)+' MHz  ·  粗线为耦合区间';
  renderSources(sample);
  renderMatrix(sample);
  renderDetails(sample);
  charts();
}

function stop() {
  clearInterval(timer);
  timer=null;
  $('play').textContent='播放';
}

function seek(index) {
  stop();
  $('time').value=Math.min(rows.length-1,Math.max(0,index));
  render();
}

function selectLink() {
  const config=report.study.scenario;
  const task=config.tasks.find(t=>t.link_id===$('link').value);
  receiver=config.receivers.find(r=>r.receiver_id===task.receiver_id);
  rows=report.samples.filter(r=>r.link_id===task.link_id);
  extent=spectrumExtent(rows,receiver);
  $('time').max=rows.length-1;
  $('time').disabled=rows.length===1;
  $('valid').textContent='有效采样 '+rows.filter(r=>r.status==='valid').length+' / '+rows.length;
  $('legend').replaceChildren(...config.emissions.map(e=>key(
    carrier(e.emission_id)+(e.emission_id===task.desired_emission_id?' · 期望':''),palette.get(e.emission_id))),
    key('接收通带','#79bfff'),element('span','实线主信道 / 虚线谱肩'));
  seek(0);
}

async function request(path, data) {
  const response=await fetch(path,data ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)} : {});
  if (!response.headers.get('content-type')?.includes('application/json')) throw Error('请使用 EM 后端提供的页面访问仿真服务。');
  const body=await response.json();
  if (!response.ok) {
    const detail=Array.isArray(body.detail)?body.detail.map(e=>e.loc.join('.')+' '+e.msg).join('；'):body.detail;
    throw Error(detail || '仿真服务返回 '+response.status);
  }
  return body;
}

async function run() {
  if (busy) return;
  busy=true;
  stop();
  const source=$('source').value;
  const block=['run','source','import','save'];
  for (const id of block) $(id).disabled=true;
  $('output').hidden=true;
  $('message').className='';
  $('message').textContent='正在计算接收频谱及逐源贡献…';
  try {
    const input=source==='file' ? fileStudy : await request(source==='current'?'/api/v1/scenario/multiband-study':v2+'/reference');
    const next=await request(v2+'/simulate',input);
    if (!next.samples?.[0]?.received_spectrum) throw Error('当前后端未提供接收频谱，请使用更新后的 EM 服务。');
    report=next;
    const config=report.study.scenario;
    const assumptions=report.assumptions;
    palette=new Map(config.emissions.map((e,i)=>[e.emission_id,colors[i%colors.length]]));
    $('link').replaceChildren(...config.tasks.map(t=>new Option(t.link_id,t.link_id)));
    $('output').hidden=false;
    $('assumptions').textContent='固定发射 / 接收增益 '+assumptions.tx_gain_dbi+' / '+assumptions.rx_gain_dbi+
      ' dBi，逐段中点估算传播损耗，未计多普勒频移。无干扰基准使用同一时刻的有效信号与噪声功率计算。';
    $('message').textContent=report.study.epoch.slice(0,10)+'  ·  '+config.emissions.length+' 个发射载波  ·  '+
      config.tasks.length+' 条接收链路  ·  间隔 '+report.study.step_sec+' s  ·  '+report.study.steps+' 个采样点';
    selectLink();
    $('save').disabled=false;
  } catch(error) {
    report=null;
    $('output').hidden=true;
    $('message').className='error';
    $('message').textContent=error.message;
  } finally {
    busy=false;
    for (const id of ['run','source','import']) $(id).disabled=false;
  }
}

$('source').onchange=run;
$('run').onclick=run;
$('link').onchange=selectLink;
$('time').oninput=()=>seek(Number($('time').value));
$('prev').onclick=()=>seek(Number($('time').value)-1);
$('next').onclick=()=>seek(Number($('time').value)+1);
$('play').onclick=()=>{
  if (timer) return stop();
  if (Number($('time').value)===rows.length-1) seek(0);
  $('play').textContent='暂停';
  timer=setInterval(()=>{
    $('time').value=Number($('time').value)+1;
    render();
    if (Number($('time').value)===rows.length-1) stop();
  },800);
};
$('zoom').onclick=()=>{
  zoom=!zoom;
  $('zoom').textContent=zoom?'显示全频谱':'聚焦接收通带';
  $('zoom').setAttribute('aria-pressed',zoom);
  charts();
};
$('difference').onclick=()=>{
  diff=!diff;
  $('difference').textContent=diff?'返回双曲线':'查看下降量';
  $('difference').setAttribute('aria-pressed',diff);
  render();
};
$('save').onclick=()=>{
  const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
  const link=element('a');
  link.download='em-multiband.json';
  link.href=url;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
};
$('import').onclick=()=>$('file').click();
$('file').onchange=async()=>{
  const file=$('file').files[0];
  if (!file) return;
  $('file').value='';
  try {
    const parsed=JSON.parse(await file.text());
    const input=parsed?.study??parsed;
    if (!input?.scenario?.tasks) throw Error('请选择多频段实验导出的 JSON 或 v2 配置。');
    fileStudy=input;
    const option=$('source').querySelector('[value=file]');
    option.hidden=false;
    option.textContent=file.name;
    $('source').value='file';
    await run();
  } catch (e) {
    $('message').className='error';
    $('message').textContent='导入失败，原结果保留。'+e.message;
  }
};

function switchView() {
  const active=location.hash==='#multiband';
  document.getElementById('multiband').hidden=!active;
  document.getElementById('classic').hidden=active;
  if (!active) return stop();
  if (!report) run();
  else charts();
}
window.addEventListener('hashchange',switchView);
window.addEventListener('resize',charts);
switchView();
