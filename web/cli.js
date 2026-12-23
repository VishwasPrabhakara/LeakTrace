// Used by app.py: one JSON request on stdin, one JSON reply on stdout.
import { fetchKey, lock, open, sealForHall } from './tlock.js'

console.log = () => {}   // tlock-js logs every key it uses
const bytes = b64 => Buffer.from(b64, 'base64')
let text = ''
for await (const part of process.stdin) text += part
const job = JSON.parse(text)
let out
if (job.lock) {
  out = await Promise.all(job.lock.map(async ({ data, hallKey }) =>
    lock(hallKey ? await sealForHall(bytes(data), bytes(hallKey)) : bytes(data), job.round)))
} else if (job.wrap) {
  const to = await crypto.subtle.importKey('spki', bytes(job.to), { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
  out = Buffer.from(await crypto.subtle.encrypt('RSA-OAEP', to, bytes(job.wrap))).toString('base64')
} else {
  out = (await open(job.open, job.key || await fetchKey(job.round))).toString('base64')
}
process.stdout.write(JSON.stringify(out))
