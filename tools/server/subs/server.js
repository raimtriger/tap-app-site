// tapapp-subs: расшифровка речи для аппки «Субтитры» в TAP APP.
// Принимает звук (WAV 16 кГц моно) из браузера, отдаёт фразы с таймингами.
// Без зависимостей, Node 20+. Ключи в /opt/tapapp-subs/.env
'use strict';
const http = require('http'), fs = require('fs'), path = require('path');

const DIR = __dirname;
const E = {};
try {
  for (const l of fs.readFileSync(path.join(DIR, '.env'), 'utf8').split('\n')) {
    const m = l.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
    if (m) E[m[1]] = m[2].replace(/^["']|["']$/g, '');
  }
} catch (e) {}
const env = (k, d) => process.env[k] || E[k] || d;

const PORT = +env('PORT', 3021);
const OFOX_KEY = env('OFOX_KEY', '');
const GROQ_KEY = env('GROQ_KEY', '');
const FREE_PER_DAY = +env('FREE_PER_DAY', 3);
const PRO_PER_DAY = +env('PRO_PER_DAY', 30);
const FREE_MAX_SEC = +env('FREE_MAX_SEC', 90);
const PRO_MAX_SEC = +env('PRO_MAX_SEC', 300);
const DAILY_CAP = +env('DAILY_CAP', 400);           // всего расшифровок в сутки на всех
const DAILY_USD = +env('DAILY_USD', 1);             // потолок трат на распознавание в сутки, $
const PRICE_MIN = +env('PRICE_PER_MIN', 0.006);     // цена минуты, $
const MAX_BYTES = 22 * 1024 * 1024;
const PAY = env('PAY_URL', 'http://127.0.0.1:3020');
const ORIGIN_OK = /^https:\/\/([a-z0-9-]+\.)?tap-app\.ru$|^http:\/\/localhost(:\d+)?$|^http:\/\/127\.0\.0\.1(:\d+)?$/;

const DB = path.join(DIR, 'usage.json');
let db = { day: '', ip: {}, user: {}, total: 0, usd: 0 };
try { db = JSON.parse(fs.readFileSync(DB, 'utf8')); } catch (e) {}
const today = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/Moscow' });
function roll() { if (db.day !== today()) db = { day: today(), ip: {}, user: {}, total: 0, usd: 0 }; db.usd = db.usd || 0; }
const cost = sec => Math.max(10, sec) / 60 * PRICE_MIN;
let saveT = 0;
function save() { clearTimeout(saveT); saveT = setTimeout(() => fs.writeFile(DB, JSON.stringify(db), () => {}), 500); }
const log = (...a) => console.log(new Date().toISOString(), ...a);

function cors(req, res) {
  const o = req.headers.origin || '';
  if (ORIGIN_OK.test(o)) {
    res.setHeader('Access-Control-Allow-Origin', o);
    res.setHeader('Vary', 'Origin');
    res.setHeader('Access-Control-Allow-Headers', 'content-type,authorization,x-duration');
    res.setHeader('Access-Control-Allow-Methods', 'GET,POST,OPTIONS');
    res.setHeader('Access-Control-Max-Age', '86400');
  }
}
function send(res, code, obj) {
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(obj));
}
function readBody(req) {
  return new Promise((ok, bad) => {
    const ch = []; let n = 0;
    req.on('data', c => { n += c.length; if (n > MAX_BYTES) { bad(new Error('big')); req.destroy(); } else ch.push(c); });
    req.on('end', () => ok(Buffer.concat(ch)));
    req.on('error', bad);
  });
}
function clientIp(req) {
  return String(req.headers['x-real-ip'] || req.headers['x-forwarded-for'] || req.socket.remoteAddress || '').split(',')[0].trim();
}

// Pro-статус через tapapp-pay (/api/me с тем же токеном)
async function whoami(auth) {
  if (!/^Bearer [\w.-]{8,}$/.test(auth || '')) return null;
  for (const p of ['/api/me', '/tapapp/api/me']) {
    try {
      const r = await fetch(PAY + p, { headers: { authorization: auth }, signal: AbortSignal.timeout(4000) });
      if (r.status === 404) continue;
      const j = await r.json();
      if (j && j.auth) return { id: String(j.id || auth.slice(-16)), pro: !!(j.life || (j.until && j.until > Date.now())) };
      return null;
    } catch (e) {}
  }
  return null;
}

// --- нормализация ответа модели в [{start,end,text}] и [{start,end,word}]
function norm(j) {
  const out = { text: '', segments: [], words: [] };
  if (!j || typeof j !== 'object') return out;
  out.text = String(j.text || '');
  const num = v => (typeof v === 'number' ? v : parseFloat(v));
  const segs = j.segments || (j.output && j.output.segments) || [];
  for (const s of segs) {
    const st = num(s.start), en = num(s.end), tx = String(s.text || s.transcript || '').trim();
    if (isFinite(st) && isFinite(en) && tx) out.segments.push({ start: st, end: en, text: tx });
  }
  for (const w of j.words || []) {
    const st = num(w.start), en = num(w.end), tx = String(w.word || w.text || '').trim();
    if (isFinite(st) && isFinite(en) && tx) out.words.push({ start: st, end: en, word: tx });
  }
  return out;
}

async function callOfox(buf, lang) {
  const fd = new FormData();
  fd.append('file', new Blob([buf], { type: 'audio/wav' }), 'audio.wav');
  // Ofox пропускает только json: текст без таймингов, время слов считает телефон по паузам
  fd.append('model', env('OFOX_MODEL', 'openai/gpt-4o-transcribe-diarize'));
  fd.append('response_format', 'json');
  fd.append('chunking_strategy', 'auto');
  if (lang) fd.append('language', lang);
  const r = await fetch('https://api.ofox.ai/v1/audio/transcriptions', {
    method: 'POST', headers: { authorization: 'Bearer ' + OFOX_KEY }, body: fd, signal: AbortSignal.timeout(170000)
  });
  const t = await r.text();
  fs.writeFile(path.join(DIR, 'last-ofox.json'), t.slice(0, 200000), () => {});
  if (!r.ok) throw new Error('ofox ' + r.status + ' ' + t.slice(0, 300));
  return norm(JSON.parse(t));
}

async function callGroq(buf, lang) {
  const fd = new FormData();
  fd.append('file', new Blob([buf], { type: 'audio/wav' }), 'audio.wav');
  fd.append('model', 'whisper-large-v3');
  fd.append('response_format', 'verbose_json');
  fd.append('timestamp_granularities[]', 'word');
  fd.append('timestamp_granularities[]', 'segment');
  if (lang) fd.append('language', lang);
  const r = await fetch('https://api.groq.com/openai/v1/audio/transcriptions', {
    method: 'POST', headers: { authorization: 'Bearer ' + GROQ_KEY }, body: fd, signal: AbortSignal.timeout(170000)
  });
  const t = await r.text();
  fs.writeFile(path.join(DIR, 'last-groq.json'), t.slice(0, 200000), () => {});
  if (!r.ok) throw new Error('groq ' + r.status + ' ' + t.slice(0, 300));
  return norm(JSON.parse(t));
}

async function transcribe(buf, lang) {
  const errs = [];
  // Groq даёт время каждого слова, поэтому он первый, если ключ есть
  if (GROQ_KEY) { try { const o = await callGroq(buf, lang); if (o.segments.length || o.words.length) return { ...o, engine: 'groq' }; } catch (e) { errs.push(e.message); } }
  if (OFOX_KEY) { try { const o = await callOfox(buf, lang); if (o.segments.length || o.text) return { ...o, engine: 'ofox' }; } catch (e) { errs.push(e.message); } }
  throw new Error(errs.join(' | ') || 'no engine');
}

let busy = 0;
const srv = http.createServer(async (req, res) => {
  cors(req, res);
  const url = new URL(req.url, 'http://x');
  const p = url.pathname.replace(/^\/tapapp-subs/, '') || '/';
  if (req.method === 'OPTIONS') { res.writeHead(204); return res.end(); }
  try {
    if (p === '/health') { roll(); return send(res, 200, { ok: true, ofox: !!OFOX_KEY, groq: !!GROQ_KEY, today: db.total, usd: +db.usd.toFixed(3), capUsd: DAILY_USD }); }
    if (p === '/limits') {
      roll();
      const me = await whoami(req.headers.authorization);
      const key = me ? 'u' + me.id : 'i' + clientIp(req);
      const used = (me ? db.user[key] : db.ip[key]) || 0;
      const per = me && me.pro ? PRO_PER_DAY : FREE_PER_DAY;
      return send(res, 200, { pro: !!(me && me.pro), left: Math.max(0, per - used), per, maxSec: me && me.pro ? PRO_MAX_SEC : FREE_MAX_SEC });
    }
    if (p === '/transcribe' && req.method === 'POST') {
      roll();
      const me = await whoami(req.headers.authorization);
      const pro = !!(me && me.pro);
      const key = me ? 'u' + me.id : 'i' + clientIp(req);
      const bag = me ? db.user : db.ip;
      const per = pro ? PRO_PER_DAY : FREE_PER_DAY, maxSec = pro ? PRO_MAX_SEC : FREE_MAX_SEC;
      if ((bag[key] || 0) >= per) return send(res, 429, { error: 'limit', pro, per });
      const dur = +req.headers['x-duration'] || 0;
      if (db.total >= DAILY_CAP || db.usd + cost(dur) > DAILY_USD) return send(res, 503, { error: 'cap' });
      if (dur > maxSec + 1) return send(res, 413, { error: 'long', maxSec, pro });
      if (busy >= 4) return send(res, 503, { error: 'busy' });
      const buf = await readBody(req);
      if (buf.length < 2000 || buf.slice(0, 4).toString() !== 'RIFF') return send(res, 400, { error: 'bad_audio' });
      busy++;
      const t0 = Date.now();
      try {
        const lang = /^[a-z]{2}$/.test(url.searchParams.get('lang') || '') ? url.searchParams.get('lang') : '';
        const o = await transcribe(buf, lang);
        bag[key] = (bag[key] || 0) + 1; db.total++; if (o.engine !== 'groq') db.usd += cost(dur); save();
        log('ok', o.engine, key, Math.round(dur) + 's', (Date.now() - t0) + 'ms', o.segments.length + 'seg', o.words.length + 'w');
        return send(res, 200, { ok: true, engine: o.engine, text: o.text, segments: o.segments, words: o.words, left: Math.max(0, per - bag[key]) });
      } finally { busy--; }
    }
    send(res, 404, { error: 'not_found' });
  } catch (e) {
    log('err', e.message);
    if (!res.headersSent) send(res, e.message === 'big' ? 413 : 502, { error: e.message === 'big' ? 'big' : 'engine' });
  }
});
srv.requestTimeout = 200000;
srv.listen(PORT, '127.0.0.1', () => log('tapapp-subs on', PORT, 'ofox', !!OFOX_KEY, 'groq', !!GROQ_KEY));
