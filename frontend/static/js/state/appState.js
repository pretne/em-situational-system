export const HIGH_RISK = ['moderate', 'severe', 'unavailable'];

export function createInitialState() {
  return {
    experiments: [],
    currentExperiment: null,
    currentCase: null,
    currentReplay: null,
    liveTrend: [],
    viewer: null,
    satellitePositions: new Map(),
    currentSnapshot: null,
    selectedSatelliteId: null,
    selectedLinkId: null,
    scenarioMode: null,
    globalExplanation: '等待态势数据。',
  };
}
