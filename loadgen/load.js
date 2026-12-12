// Open-model load driven by a generated schedule (scripts/loadgen-schedule.py).
// Same profile + seed -> same arrival-rate stages and the same CPU cost per request index.
// TARGET_URL (env) selects the endpoint (default: the v0.3 qos-app); cpu_ms is sent as a
// query parameter (ubench ignores it: its graph sets the work). schedule.time_unit is
// '1s' unless the scenario scaled the rates (then '1m', rates per minute).
// Optional (type: container apps): METHOD (default GET), BODY (sent as is, with
// CONTENT_TYPE, default application/json) and SEND_CPU_MS=0 (do not add ?cpu_ms=).
import http from 'k6/http';
import exec from 'k6/execution';

const schedule = JSON.parse(open('/scripts/schedule.json'));
const target = __ENV.TARGET_URL || 'http://qos-app.apps:8080/work';
const method = (__ENV.METHOD || 'GET').toUpperCase();
const body = __ENV.BODY === undefined ? null : __ENV.BODY;
const sendCpuMs = (__ENV.SEND_CPU_MS || '1') !== '0';
const params = { tags: { name: 'work' } };
if (body !== null) {
  params.headers = { 'Content-Type': __ENV.CONTENT_TYPE || 'application/json' };
}

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  scenarios: {
    load: {
      executor: 'ramping-arrival-rate',
      startRate: schedule.start_rate,
      timeUnit: schedule.time_unit || '1s',
      // Enough VUs up front: a saturated node holds requests for seconds, and
      // allocating VUs late shows up as dropped iterations (a k6 artifact).
      preAllocatedVUs: Math.min(400, Math.max(50, schedule.peak_rate * 10)),
      maxVUs: 600,
      stages: schedule.stages,
    },
  },
};

// Deterministic uniform number in [0, 1) for request number i (no Math.random: it has no seed).
function unit(seed, i) {
  let t = (seed * 0x9e3779b1 + i * 0x85ebca77) >>> 0;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}

export default function () {
  const cost = schedule.cpu_ms;
  const i = exec.scenario.iterationInTest;
  const ms = cost.jitter ? cost.mean * (1 + cost.jitter * (2 * unit(schedule.seed, i) - 1)) : cost.mean;
  const sep = target.includes('?') ? '&' : '?';
  const url = sendCpuMs ? `${target}${sep}cpu_ms=${ms.toFixed(1)}` : target;
  http.request(method, url, body, params);
}

// One machine-readable line; scripts/load-run.sh extracts it to k6-summary.json.
export function handleSummary(data) {
  return { stdout: 'K6_SUMMARY ' + JSON.stringify({ metrics: data.metrics, state: data.state }) + '\n' };
}
