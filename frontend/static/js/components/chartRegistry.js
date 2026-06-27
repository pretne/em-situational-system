export function createDashboardCharts() {
  return {
    trendChart: echarts.init(document.getElementById('trendChart')),
    spectrumChart: echarts.init(document.getElementById('spectrumChart')),
    sinrChart: echarts.init(document.getElementById('sinrChart')),
    comparisonChart: echarts.init(document.getElementById('comparisonChart')),
  };
}
