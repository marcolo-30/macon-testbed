// Ramping request rate against the QoS app.
// Each request costs CPU_MS of CPU time, so the offered load in cores is rate * CPU_MS / 1000.
import http from 'k6/http';

export const options = {
  scenarios: {
    ramp: {
      executor: 'ramping-arrival-rate',
      startRate: 5,
      timeUnit: '1s',
      preAllocatedVUs: 50,
      maxVUs: 300,
      stages: [
        { target: 5, duration: '30s' },   // baseline: 0.25 cores
        { target: 12, duration: '30s' },  // 0.6 cores
        { target: 25, duration: '60s' },  // 1.25 cores: above the edge limit (1 core)
        { target: 5, duration: '30s' },   // recovery
      ],
    },
  },
};

export default function () {
  http.get(`http://qos-app.apps:8080/work?cpu_ms=${__ENV.CPU_MS || 50}`);
}
