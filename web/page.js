import { fetchKey, open, openInHall } from './tlock.js'

console.log = () => {}   // tlock-js logs every key it uses
const $ = id => document.getElementById(id)
const b64 = buffer => btoa(String.fromCharCode(...new Uint8Array(buffer)))
const say = (id, text, tone = '') => { $(id).textContent = text; $(id).className = tone }
let exams = [], paper = null, rows = [], locked = {}

async function api(path, options) {
  const r = await fetch(path, options).catch(() => { throw Error('No connection. Check your internet and try again.') })
  const out = await r.json().catch(() => ({}))
  if (!r.ok) throw Error(out.error || 'The server had a problem. Please try again.')
  return out
}
const post = (path, data) => api(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(data) })

// Run a button's job once at a time and show any error beside it.
const run = (id, sayId, busy, job) => $(id).addEventListener('click', async () => {
  $(id).disabled = true
  say(sayId, busy)
  try { await job() } catch (e) { say(sayId, e.message, 'bad') }
  $(id).disabled = false
  show()
})

// ---- device keys stay in this browser and cannot be exported ----
const store = (mode, act) => new Promise((ok, no) => {
  const r = indexedDB.open('leaktrace', 1)
  r.onupgradeneeded = () => r.result.createObjectStore('halls')
  r.onerror = () => no(Error('This browser blocks storage, so it cannot be paired.'))
  r.onsuccess = () => { const q = act(r.result.transaction('halls', mode).objectStore('halls')); q.onsuccess = () => ok(q.result); q.onerror = () => no(q.error) }
})
const exam = () => exams.find(e => e.id === $('exam').value)
const centre = () => Number($('centre').value)
const hallKey = () => store('readonly', s => s.get(`${exam().id}/${centre()}`)).catch(() => null)
const codes = id => { try { return JSON.parse(localStorage.getItem(`codes/${id}`)) || {} } catch { return {} } }

// ---- drawing ----
const time = iso => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })

function tick() {
  const e = exam()
  if (!e) return
  const left = Math.ceil((new Date(e.release) - Date.now()) / 1000), done = left <= 0
  $('clock').className = done ? 'open' : ''
  $('clockText').textContent = done ? 'Exam time reached' : `Locked until ${time(e.release)}`
  const pad = n => String(n).padStart(2, '0')
  $('left').textContent = done ? 'Key is public' : `${left >= 3600 ? Math.floor(left / 3600) + ':' : ''}${pad(Math.floor(left / 60) % 60)}:${pad(left % 60)}`
  if (tick.done !== done) { tick.done = done; show() }
}

async function show() {
  const e = exam()
  for (const id of ['centre', 'pair', 'open']) $(id).disabled = !e
  if (!e) return
  const paired = Boolean(await hallKey())
  $('pairing').hidden = paired
  $('hall').hidden = !paired
  $('open').disabled = new Date(e.release) > Date.now()
  $('open').textContent = $('open').disabled ? 'Opens at exam time' : 'Open the paper'
  $('print').disabled = $('leak').disabled = !paper
}

function drop() {   // forget the open paper when another one is picked
  if (paper) URL.revokeObjectURL(paper.url)
  paper = null
  $('page').hidden = true
  $('cipher').hidden = $('clock').hidden = false
}

async function pickCentre() {
  drop()
  say('hallSay', '')
  const e = exam(), c = centre()
  if (!e) return
  $('code').value = codes(e.id)[c] || ''
  show()
  const id = `${e.id}/${c}`
  try { locked[id] ??= (await api(`exams/${e.id}/locked?centre=${c}`)).locked } catch (x) { return say('hallSay', x.message, 'bad') }
  if (exam()?.id === e.id && centre() === c) $('cipher').textContent = locked[id].slice(0, 6000)
}

async function pickExam() {
  const e = exam()
  $('centre').replaceChildren(...(e ? e.centres : []).map(c => new Option(c, c)))
  tick.done = undefined
  tick()
  await Promise.all([pickCentre(), drawLog()])
}

async function loadExams(pick) {
  exams = await api('exams')
  $('exam').replaceChildren(...(exams.length ? exams.map(e => new Option(`${new Date(e.release).toLocaleDateString()}, ${time(e.release)}`, e.id)) : [new Option('No papers yet', '')]))
  if (pick) $('exam').value = pick
  await pickExam()
}

// ---- custody log, checked here rather than trusted ----
async function check(list) {
  let prev = ''
  for (const [i, r] of list.entries()) {
    const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${prev}\n${r.body}`))), b => b.toString(16).padStart(2, '0')).join('')
    if (r.prev !== prev || r.hash !== hash) return i
    prev = r.hash
  }
  return -1
}

function describe(b) {
  if (b.event === 'photo traced') return b.centre === null ? 'Not sure' : `Centre ${b.centre}, score ${b.score}`
  if (b.event === 'paper locked') return `Until ${time(b.release)}, ${Object.keys(b.sha256).length - 1} centre copies`
  return `Centre ${b.centre}${b.students_seated ? ', students seated' : ''}`
}

async function drawRows() {
  const broken = await check(rows)
  $('log').replaceChildren(...rows.map((r, i) => {
    const b = JSON.parse(r.body), li = document.createElement('li')
    if (broken >= 0 && i >= broken) li.className = 'broken'
    for (const text of [time(b.at), b.event[0].toUpperCase() + b.event.slice(1), describe(b)]) li.append(Object.assign(document.createElement('span'), { textContent: text }))
    li.append(Object.assign(document.createElement('code'), { textContent: r.hash.slice(0, 16), title: r.hash }))
    return li
  }))
  if (broken < 0) say('logSay', rows.length ? `Chain intact: ${rows.length} ${rows.length === 1 ? 'entry' : 'entries'} checked.` : '', 'good')
  else say('logSay', `Tampering found at entry ${broken + 1}. Nothing from there on can be trusted.`, 'bad')
}

async function drawLog() {
  const e = exam()
  $('tamper').disabled = !e
  $('tamper').textContent = 'Change an entry to test it'
  rows = e ? await api(`exams/${e.id}/log`).catch(() => []) : []
  await drawRows()
}

$('tamper').addEventListener('click', async () => {
  if ($('tamper').textContent === 'Undo the change') return drawLog()
  // Only this browser's copy changes; the real log cannot be edited from here.
  const i = rows.length - 1
  rows[i] = { ...rows[i], body: rows[i].body.replace(/"at": "[^"]+"/, '"at": "2026-01-01T00:00:00+00:00"') }
  $('tamper').textContent = 'Undo the change'
  await drawRows()
})

// ---- actions ----
run('create', 'lockSay', 'Marking and locking a copy for each centre...', async () => {
  const e = await post('exams', { minutes: Number($('minutes').value) })
  try { localStorage.setItem(`codes/${e.id}`, JSON.stringify(e.codes)) } catch { /* codes then last until reload */ }
  await loadExams(e.id)
  say('lockSay', `Locked until ${time(e.release)}. ${e.centres.length} centre copies are ready.`, 'good')
})

run('pair', 'hallSay', 'Pairing...', async () => {
  const e = exam(), c = centre(), rsa = { name: 'RSA-OAEP', hash: 'SHA-256' }
  const pair = await crypto.subtle.generateKey({ ...rsa, modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]) }, false, ['encrypt', 'decrypt'])
  await store('readonly', s => s.count())   // the code works once, so make sure the key can be saved first
  const { key } = await post(`exams/${e.id}/pair`, { centre: c, code: $('code').value, publicKey: b64(await crypto.subtle.exportKey('spki', pair.publicKey)) })
  const raw = await crypto.subtle.decrypt(rsa, pair.privateKey, Uint8Array.from(atob(key), x => x.charCodeAt(0)))
  const aes = await crypto.subtle.importKey('raw', raw, 'AES-GCM', false, ['decrypt'])
  await store('readwrite', s => s.put(aes, `${e.id}/${c}`))
  say('hallSay', '')
  await drawLog()
})

run('open', 'hallSay', 'Getting the key from drand...', async () => {
  if (!$('seated').checked) throw Error('First confirm that students are seated.')
  const e = exam(), c = centre(), typed = $('key').value.replace(/\s/g, '').toLowerCase()
  if (typed && !/^[0-9a-f]{96}$/.test(typed)) throw Error('The key must be 96 characters, using 0-9 and a-f.')
  const start = performance.now(), key = typed || await fetchKey(e.round)
  const got = performance.now()
  const sealed = await open(locked[`${e.id}/${c}`], key).catch(() => { throw Error('That key does not open this paper.') })
  const png = await openInHall(sealed, await hallKey())
  drop()
  paper = { url: URL.createObjectURL(new Blob([png], { type: 'image/png' })), exam: e.id }
  $('page').src = paper.url
  $('page').hidden = false
  $('cipher').hidden = $('clock').hidden = true
  say('hallSay', `Opened. ${typed ? 'Typed key accepted' : `Key arrived in ${((got - start) / 1000).toFixed(1)} s`}.`, 'good')
  await post(`exams/${e.id}/report`, { centre: c, event: 'opened in hall' })
  await drawLog()
})

$('print').addEventListener('click', async () => {
  print()
  try { await post(`exams/${paper.exam}/report`, { centre: centre(), event: 'printed' }); await drawLog() } catch (e) { say('hallSay', e.message, 'bad') }
})

async function trace(blob, id) {
  if (blob.size > 4e6) throw Error('That photo is over 4 MB. Send a smaller one.')
  const r = await api(`trace?exam=${id}`, { method: 'POST', headers: { 'content-type': 'application/octet-stream' }, body: blob })
  if (r.centre === null) say('traceSay', 'Not sure. The match is too weak to name a centre.')
  else say('traceSay', `Centre ${r.centre}. Score ${r.score}, and 5.5 is needed to name a centre.`, 'good')
  if (id !== 'sample') await drawLog()
}

$('photo').addEventListener('change', async () => {
  const f = $('photo').files[0]
  if (!f) return
  say('traceSay', 'Reading the photo...')
  try { await trace(f, exam()?.id || 'sample') } catch (e) { say('traceSay', e.message, 'bad') }
  $('photo').value = ''
})

run('sample', 'traceSay', 'Reading the sample photo...', async () => trace(await (await fetch('sample.jpg')).blob(), 'sample'))

run('leak', 'traceSay', 'Tilting, blurring and compressing the page, then tracing it...', async () => {
  const c = document.createElement('canvas'), g = c.getContext('2d'), img = $('page')
  c.width = 1500; c.height = 1900
  g.fillStyle = '#444'; g.fillRect(0, 0, c.width, c.height)
  g.translate(750, 950); g.rotate((Math.random() - .5) * .14); g.filter = 'blur(1px)'
  g.drawImage(img, -620, -877, 1240, 1754)
  await trace(await new Promise(ok => c.toBlob(ok, 'image/jpeg', .6)), paper.exam)
})

$('exam').addEventListener('change', pickExam)
$('centre').addEventListener('change', pickCentre)
setInterval(tick, 500)
show()
loadExams().catch(e => say('lockSay', e.message, 'bad')).finally(() => fetch('warm').catch(() => {}))
