import test from 'node:test';
import assert from 'node:assert/strict';
import {ciPlotData, interval} from './evidence.mjs';

test('a zero effect with a real interval is plotted; missing intervals never become zero-width bars', () => {
  const data = ciPlotData([{label: '可观测', value: 0, ci: [-1, 2]}, {label: '无配对', value: null, ci: null},
    {label: '仅点估计', value: 4, ci: null}]);
  assert.deepEqual(data, [{label: '可观测', value: 0, anchor: 0, low: -1, high: 2}]);
  assert.equal(interval({ci: null}), '区间无定义');
});

test('percentile limits outside the estimate are not enlarged or clipped to match the marker', () => {
  const [p] = ciPlotData([{label: '偏态', value: -2, ci: [1, 7]}]);
  assert.equal(p.value, -2);
  assert.equal(p.anchor, 1);
  assert.equal(p.anchor - p.low, 0);
  assert.equal(p.high - p.anchor, 6);
});
