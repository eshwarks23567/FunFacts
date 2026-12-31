// Open-loop load: requests start on schedule even if the server falls behind.
// The request mix is an assumption: 65% exact, 15% plural, 10% returning reader, 5% misspelt, 5% unknown topic.
import http from 'k6/http';
import { check } from 'k6';
import { Trend } from 'k6/metrics';

const server = new Trend('server_ms', true);
const RATE = Number(__ENV.RATE || 2000);
const shared = { executor: 'constant-arrival-rate', rate: RATE, timeUnit: '1s', preAllocatedVUs: 300, maxVUs: 1000 };
export const options = {
  discardResponseBodies: false,
  scenarios: {
    warm: { ...shared, rate: Math.ceil(RATE / 4), duration: '10s', tags: { phase: 'warm' } },
    peak: { ...shared, startTime: '10s', duration: __ENV.DURATION || '45s', tags: { phase: 'peak' } },
  },
  summaryTrendStats: ['count', 'med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    'server_ms{phase:peak}': ['p(99)<50'],
    'server_ms{phase:peak,kind:exact}': ['p(99)<50'],
    'server_ms{phase:peak,kind:plural}': ['p(99)<50'],
    'server_ms{phase:peak,kind:returning}': ['p(99)<50'],
    'server_ms{phase:peak,kind:misspelt}': ['p(99)<50'],
    'server_ms{phase:peak,kind:unknown}': ['p(99)<50'],
    'checks{phase:peak}': ['rate>0.999'],
    'http_reqs{phase:peak}': [`rate>0`],
    dropped_iterations: ['count<1'],
  },
};
const SYL = ['ba,ko,lin,mar,tes,vu,zor,phi,gre,sna', 'do,ri,pel,ta,mu,sho,ken,bri,lo,wax', 'n,rk,st,l,m,sh,p,th,ck,d',
  'ca,fo,hun,je,pli,qua,ro,sti,wen,yo', 'bi,do,fa,gu,lem,na,pu,rin,so,ve', 't,x,ng,b,r,lt,mp,sk,g,nd'].map(s => s.split(','));
function name(i) {
  const j = (i * 7919 + 13) % 1000000;
  return SYL.map((s, p) => (p === 3 ? ' ' : '') + s[Math.floor(j / 10 ** p) % 10]).join('');
}
export default function () {
  const x = Math.random();
  const kind = __ENV.KIND || (x < .65 ? 'exact' : x < .8 ? 'plural' : x < .9 ? 'returning' : x < .95 ? 'misspelt' : 'unknown'); // KIND=exact runs one kind alone
  const r = 1 + Math.floor(Math.random() * 5000000);
  let i = 1 + Math.floor(200000 * Math.random() ** 3);           // a few topics are far more popular
  if (kind === 'returning') i = r % 200000 + 1;
  let q = name(i);
  if (kind === 'plural') q += 's';
  if (kind === 'misspelt') q = q.slice(0, 2) + q[3] + q[2] + q.slice(4); // two letters swapped
  if (kind === 'unknown') q = 'unheard of ' + Math.floor(Math.random() * 1e6).toString(36);
  const res = http.get(`${__ENV.URL}/api/facts?topic=${encodeURIComponent(q)}&reader=r${r}&age=${x * 1000 % 2 < 1 ? '6-8' : '9-12'}&n=5`,
    { tags: { kind, name: 'fetch' } });
  server.add(parseFloat((res.headers['Server-Timing'] || 'dur=99999').split('dur=')[1]), { kind });
  const body = res.status === 200 ? JSON.parse(res.body) : { facts: [] };
  check(res, {
    'status 200': a => a.status === 200,
    [`right answer, ${kind}`]: () => kind === 'unknown' ? body.status === 'preparing' : body.status === 'ok' && body.topic.id === i,
    'no repeat for returning reader': () => kind !== 'returning' || body.facts.every(f => (f.id - 1) % 50 >= 5),
  });
}
export function handleSummary(d) {
  const m = d.metrics, row = k => (m[k] ? m[k].values : null);
  const out = { rate: RATE, peak: row('server_ms{phase:peak}'), checks: row('checks{phase:peak}'), sent: row('http_reqs{phase:peak}'), dropped: row('dropped_iterations') };
  for (const k of ['exact', 'plural', 'returning', 'misspelt', 'unknown']) out[k] = row(`server_ms{phase:peak,kind:${k}}`);
  for (const c of d.root_group.checks) if (c.fails) out[`failed: ${c.name}`] = `${c.fails} of ${c.fails + c.passes}`;
  return { stdout: Object.entries(out).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join('\n') + '\n' };
}
