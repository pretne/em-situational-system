// SVG primitives use text nodes so IDs in uploaded scenarios never become markup.
const NS = 'http://www.w3.org/2000/svg';
export const colors = ['#62e0d1', '#ffbd68', '#ac98ff', '#63b5ff', '#ff829f', '#b1df77'];
const grid = '#2f465e';
const mhz = hz => hz / 1e6;
export const fmt = n => Number(n.toFixed(5)).toString();
const decibels = mw => 10 * Math.log10(mw);
export const baseline = row => row.status === 'valid' ? decibels(row.signal_mw / row.noise_mw) : null;
export const decline = row => row.status === 'valid' ? 10 * Math.log1p(row.interference_mw / row.noise_mw) / Math.LN10 : null;

function svgNode(parent, tag, attrs, text) {
  const element = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  if (text != null) element.textContent = text;
  parent.append(element);
  return element;
}

function axes(container, label, [x0, x1], [y0, y1], units) {
  const width = Math.max(container.clientWidth, 240);
  const left = 55, right = width - 23, top = 27, bottom = 206;
  const x = v => left + (v - x0) / (x1 - x0) * (right - left);
  const y = v => bottom - (v - y0) / (y1 - y0) * (bottom - top);
  container.replaceChildren();
  const svg = svgNode(container, 'svg', {viewBox: '0 0 ' + width + ' 242', role:'img', 'aria-label':label});
  const draw = (tag, attrs, text) => svgNode(svg, tag, attrs, text);
  const line = (x1,y1,x2,y2,stroke,extra={}) => draw('line',{x1,y1,x2,y2,stroke,...extra});
  const caption = (x,y,text,anchor='start') => draw('text',{x,y,'text-anchor':anchor},text);
  caption(0,14,units[1]);
  caption(right,14,units[0],'end');
  for (let i=0; i<=4; i++) {
    const t = y0 + i * (y1 - y0) / 4;
    line(left,y(t),right,y(t),grid);
    caption(left-9,y(t)+4,fmt(t),'end');
  }
  const count = Math.max(1, Math.min(6, Math.floor((right-left)/86)));
  for (let i=0; i<=count; i++) {
    const v=x0 + (x1-x0)*i/count;
    caption(x(v),bottom+22,fmt(Number(v.toFixed(x1-x0<2 ? 4 : 2))),i===count?'end':'middle');
  }
  return {svg,draw,line,x,y,left,right,top,bottom};
}

export function spectrumChart(element, sample, receiver, extent, palette, zoom) {
  const center = mhz(receiver.center_hz);
  const half = mhz(receiver.bandwidth_hz) / 2;
  const lo = center-half, hi = center+half;
  const [xmin, xmax] = zoom ? [lo-half*.35,hi+half*.35] : extent.frequency;
  const {draw,line,x,y,top,bottom} = axes(element,'滤波前接收功率谱密度与通带',
    [xmin,xmax],extent.density,['MHz','dBm/MHz']);
  const clip = (a,b) => [Math.max(xmin,mhz(a)),Math.min(xmax,mhz(b))];
  const band = (a,b,fill,opacity) => {
    if (a<b) draw('rect',{x:x(a),y:top,width:x(b)-x(a),height:bottom-top,fill,opacity});
  };
  band(lo,hi,'#63b5ff',.16);
  for (const f of [lo,hi]) line(x(f),top,x(f),bottom,'#79bfff',{'stroke-dasharray':'4 3'});
  const response = receiver.response || [];
  const peak = response.reduce((v,r)=>Math.min(v,r.attenuation_db), Infinity);
  for (const r of response) {
    const [a,b]=clip(receiver.center_hz+r.offset_low_hz,receiver.center_hz+r.offset_high_hz);
    if (a>=b) continue;
    const weight = 10 ** ((peak-r.attenuation_db)/10);
    const level = bottom-weight*(bottom-top);
    const mark=line(x(a),level,x(b),level,'#79bfff',{'stroke-dasharray':'3 3','stroke-width':2});
    svgNode(mark,'title',{},'接收功率响应 '+fmt(weight*100)+'%');
  }
  for (const row of sample.contributions) {
    const [a,b] = clip(row.low_hz,row.high_hz);
    band(a,b,palette.get(row.emission_id),.18);
  }
  for (const row of sample.received_spectrum) {
    const [a,b] = clip(row.low_hz,row.high_hz);
    if (a>=b) continue;
    const density = decibels(row.psd_mw_hz)+60;
    const color = palette.get(row.emission_id);
    const level=y(density);
    draw('rect',{x:x(a),y:level,width:x(b)-x(a),height:bottom-level,fill:color,opacity:.08});
    const stroke=line(x(a),level,x(b),level,color,{'stroke-width':3,
      'stroke-dasharray':row.component==='main'?'none':'7 3'});
    svgNode(stroke,'title',{},row.emission_id+' · '+fmt(mhz(row.low_hz))+'–'+fmt(mhz(row.high_hz))+' MHz · '+density.toFixed(4)+' dBm/MHz');
  }
  for (const row of sample.contributions) {
    const [a,b] = clip(row.low_hz,row.high_hz);
    if (a<b) line(x(a),y(decibels(row.psd_mw_hz)+60),x(b),y(decibels(row.psd_mw_hz)+60),
      palette.get(row.emission_id),{'stroke-width':5});
  }
}

// Keep axes fixed during time playback, including samples with no visible source.
export function spectrumExtent(samples, receiver) {
  let low = mhz(receiver.center_hz-receiver.bandwidth_hz/2);
  let high = mhz(receiver.center_hz+receiver.bandwidth_hz/2);
  let min=Infinity,max=-Infinity;
  for (const r of receiver.response || []) {
    low=Math.min(low,mhz(receiver.center_hz+r.offset_low_hz));
    high=Math.max(high,mhz(receiver.center_hz+r.offset_high_hz));
  }
  for (const s of samples) for (const r of s.received_spectrum) {
    low=Math.min(low,mhz(r.low_hz)); high=Math.max(high,mhz(r.high_hz));
    const value=decibels(r.psd_mw_hz)+60;
    min=Math.min(min,value); max=Math.max(max,value);
  }
  const pad=(high-low)*.055;
  return {frequency:[low-pad,high+pad],density:Number.isFinite(min)
    ? [Math.floor((min-3)/4)*4,Math.ceil((max+3)/4)*4] : [-140,-80]};
}

export function trendChart(container, rows, index, step, diff, seek) {
  const series=diff ? [[decline,colors[1]]] : [[baseline,colors[1]],[r=>r.sinr_db,colors[0]]];
  const last=Math.max(1,rows.length-1)*step;
  let min=Infinity,max=-Infinity;
  for (const row of rows) for (const [get] of series) {
    const v=get(row);
    if (v!=null) { min=Math.min(min,v);max=Math.max(max,v); }
  }
  const bounds=diff ? [0,Math.max(.0001,Math.ceil(max*1.05*10000)/10000)]
    : Number.isFinite(min) ? [Math.floor((min-1)/2)*2,Math.ceil((max+1)/2)*2] : [0,4];
  const {svg,draw,line,x,y,left,right,top,bottom}=axes(container,diff?'SINR 下降量':'SINR 与无干扰基准',
    [0,last],bounds,['秒','dB']);
  line(x(step*index),top,x(step*index),bottom,'#cfdeed',{'stroke-dasharray':'3 4'});
  for (const [get,color] of series) {
    let path='',connected=false;
    rows.forEach((r,i)=>{
      const v=get(r);
      if (v==null) { connected=false;return; }
      path+=(connected?'L':'M')+x(i*step)+' '+y(v);
      connected=true;
      if (i===index || rows.length<80) {
        const marker=draw('circle',{cx:x(i*step),cy:y(v),r:i===index?4.5:2.3,fill:color});
        svgNode(marker,'title',{},i*step+' s · '+v.toFixed(6)+' dB');
      }
    });
    draw('path',{d:path,stroke:color,fill:'none','stroke-width':get===baseline?4:2,
      'stroke-dasharray':get===baseline?'6 4':'none'});
  }
  svg.addEventListener('click',e=>{
    const px = new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse()).x;
    seek(Math.round((px-left)/(right-left)*(rows.length-1)));
  });
}
