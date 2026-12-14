const api = '/api/v1/research/coexistence';
const byId = (id) => document.getElementById(id);
const scenario = byId('scenario');
const status = byId('status');
const time = byId('time');
const prompt = byId('prompt');
const buttons = ['reference', 'draft', 'run'].map(byId);
const examples = {
  out_of_band: prompt.value,
  adjacent: 'A 使用 12000 MHz、B 使用 12120 MHz，两者带宽为 50 MHz。让 B 的 75 MHz 肩部进入 A 接收通带，功率均为 30 dBm，选一个可见的合成站址。',
  co_channel: '两套民用系统的下行主信道均设为 12000 MHz、50 MHz 带宽，发射功率均为 30 dBm。在赤道原点观察同频重叠。',
  reference: '只开启 A 的下行，使用 12000 MHz、50 MHz 带宽和 30 dBm 发射功率。在赤道原点观察链路。',
};
let report = null;

async function request(path, payload) {
  const options = payload === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  };
  const response = await fetch(`${api}${path}`, options);
  const result = await response.json();
  if (!response.ok) {
    const details = Array.isArray(result.detail)
      ? result.detail.map((entry) => `${entry.loc.join('.')}：${entry.msg}`).join('；') : result.detail;
    throw new Error(details || `HTTP ${response.status}`);
  }
  return result;
}

function action(task) {
  return async () => {
    buttons.forEach((button) => { button.disabled = true; });
    status.textContent = '处理中…';
    try {
      await task();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
    }
  };
}

function plot(canvas, bounds, labels, draw) {
  const width = canvas.clientWidth;
  const height = Number(canvas.dataset.height);
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  const [xmin, xmax, ymin, ymax] = bounds;
  const x = (value) => 55 + (width - 75) * (value - xmin) / (xmax - xmin);
  const y = (value) => 20 + (height - 68) * (ymax - value) / (ymax - ymin);
  ctx.font = '12px system-ui';
  ctx.fillStyle = '#bdcedf';
  ctx.fillText(labels[1], 2, 12);
  for (let index = 0; index <= 4; index += 1) {
    const reading = ymin + (ymax - ymin) * index / 4;
    const point = xmin + (xmax - xmin) * index / 4;
    ctx.fillText(reading.toFixed(0), 10, y(reading) + 4);
    ctx.fillText(point.toFixed(0), x(point) - 13, height - 28);
    ctx.strokeStyle = '#38506a';
    ctx.beginPath();
    ctx.moveTo(x(xmin), y(reading));
    ctx.lineTo(x(xmax), y(reading));
    ctx.stroke();
  }
  ctx.fillText(labels[0], width - 40, height - 7);
  draw(ctx, x, y, y(ymin) - y(ymax));
}

function line(ctx, color, x1, y1, x2, y2) {
  ctx.strokeStyle = color;
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
}

function render() {
  if (!report) return;
  const sample = report.samples[Number(time.value)];
  const [passLow, passHigh] = report.receive_passband_mhz;
  const segments = report.samples.flatMap((row) => row.spectrum);
  const densities = segments.map((row) => row.psd_dbm_per_mhz);
  const low = Math.min(passLow, ...segments.map((row) => row.low_mhz));
  const high = Math.max(passHigh, ...segments.map((row) => row.high_mhz));
  plot(byId('spectrum'), [low - 10, high + 10, Math.min(-110, ...densities) - 5, Math.max(-90, ...densities) + 5],
    ['MHz', 'dBm/MHz'], (ctx, x, y, plotHeight) => {
      ctx.fillStyle = '#d1c2ff33';
      ctx.fillRect(x(passLow), 20, x(passHigh) - x(passLow), plotHeight);
      for (const segment of sample.spectrum) {
        const level = y(segment.psd_dbm_per_mhz);
        line(ctx, segment.source === 'system_a' ? '#77d8f1' : '#ffc473',
          x(segment.low_mhz), level, x(segment.high_mhz), level);
      }
    });
  const visible = report.samples.filter((row) => row.sinr_db !== null).map((row) => row.sinr_db);
  const maxTime = Math.max(1, report.samples.at(-1).elapsed_sec);
  plot(byId('series'), [0, maxTime, Math.min(0, ...visible) - 1, Math.max(0, ...visible) + 1],
    ['s', 'dB'], (ctx, x, y) => {
      report.samples.forEach((current, index) => {
        if (current.sinr_db === null) return;
        const previous = report.samples[index - 1];
        const dotX = x(current.elapsed_sec);
        const dotY = y(current.sinr_db);
        if (previous?.sinr_db != null) {
          line(ctx, '#77d8f1', x(previous.elapsed_sec), y(previous.sinr_db), dotX, dotY);
        }
        ctx.fillStyle = index === Number(time.value) ? '#ffc473' : '#77d8f1';
        ctx.fillRect(dotX - 2, dotY - 2, 5, 5);
      });
    });
  byId('elapsed').textContent = `${sample.elapsed_sec} s`;
  byId('coupling').textContent = `主信道重叠 ${report.main_overlap_mhz.toFixed(1)} MHz · 通带内干扰 ${sample.interference_dbm?.toFixed(2) ?? '无'}${sample.interference_dbm == null ? '' : ' dBm'}`;
  byId('contributions').replaceChildren(...sample.contributions.map((row) => {
    const item = document.createElement('li');
    const component = row.component === 'in_band' ? '主信道' : '带外肩部';
    item.textContent = `系统 B ${component} · ${row.low_mhz}–${row.high_mhz} MHz · ${(10 * Math.log10(row.power_mw)).toFixed(2)} dBm`;
    return item;
  }));
  byId('sample').textContent = sample.signal_visible ? `所选时刻 SINR ${sample.sinr_db.toFixed(2)} dB` : '所选时刻系统 A 不可见';
}

function show(result) {
  report = result;
  time.max = result.samples.length - 1;
  time.value = 0;
  time.disabled = result.samples.length < 2;
  byId('download').disabled = false;
  render();
}

byId('reference').addEventListener('click', action(async () => {
  scenario.value = JSON.stringify(await request(`/reference/${byId('case').value}`), null, 2);
  byId('attempts').replaceChildren();
  status.textContent = '已载入基准参数，可修改后运行。';
}));
byId('draft').addEventListener('click', action(async () => {
  const fixedParameters = JSON.parse(byId('fixed').value.trim() || '{}');
  const result = await request('/draft', { prompt: prompt.value, expected_case: byId('case').value, fixed_parameters: fixedParameters });
  byId('attempts').replaceChildren(...result.attempts.map((attempt) => {
    const li = document.createElement('li');
    li.textContent = attempt.issues.map((issue) => `${issue.field}（${issue.code}） ${issue.message}`).join('；') || '试跑通过';
    return li;
  }));
  if (result.draft != null) scenario.value = JSON.stringify(result.draft, null, 2);
  status.textContent = result.ready ? '试跑通过，可确认仿真。' : '草案未通过。可检查反馈或载入基准参数。';
}));
byId('run').addEventListener('click', action(async () => {
  show(await request('/simulate', JSON.parse(scenario.value)));
  status.textContent = '仿真完成。';
}));
byId('download').addEventListener('click', () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'em-coexistence.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
time.addEventListener('input', render);
byId('case').addEventListener('change', () => {
  if (Object.values(examples).includes(prompt.value)) prompt.value = examples[byId('case').value];
});
window.addEventListener('resize', render);
function initClassic() {
  if (location.hash === '#multiband') return;
  if (!scenario.value) byId('reference').click();
  else requestAnimationFrame(render);
}
window.addEventListener('hashchange', initClassic);
initClassic();
