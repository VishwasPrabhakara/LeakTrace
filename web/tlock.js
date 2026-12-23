// Time lock shared by the server (locking) and the browser (opening). The crypto is drand's own tlock-js.
import { timelockEncrypt, timelockDecrypt, defaultChainInfo as info, Buffer } from 'tlock-js'

const HOSTS = ['https://api.drand.sh', 'https://api2.drand.sh', 'https://api3.drand.sh', 'https://drand.cloudflare.com']

const client = get => ({ options: { disableBeaconVerification: false, noCache: false }, chain: () => ({ info: async () => info }), get })

export async function fetchKey(round) {
  for (const host of HOSTS) {
    try {
      const r = await fetch(`${host}/${info.hash}/public/${round}`, { signal: AbortSignal.timeout(6000) })
      if (r.ok) return (await r.json()).signature
    } catch { /* try the next host */ }
  }
  throw Error('The key could not be fetched from drand.')
}

// The library checks the key against drand's public key, so a wrong or fake key is refused.
export async function open(locked, key) {
  const bytes = Uint8Array.from(key.match(/../g), h => parseInt(h, 16))
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  const randomness = Array.from(hash, b => b.toString(16).padStart(2, '0')).join('')
  return timelockDecrypt(locked, client(async round => ({ round, randomness, signature: key })))
}

export const lock = (bytes, round) => timelockEncrypt(round, Buffer.from(bytes), client())

// Second lock: only the paired hall device holds this AES key, so a stolen file stays shut after exam time.
export async function sealForHall(bytes, rawKey) {
  const key = await crypto.subtle.importKey('raw', rawKey, 'AES-GCM', false, ['encrypt'])
  const iv = crypto.getRandomValues(new Uint8Array(12))
  return Buffer.concat([iv, new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, bytes))])
}

export const openInHall = (sealed, key) =>
  crypto.subtle.decrypt({ name: 'AES-GCM', iv: sealed.subarray(0, 12) }, key, sealed.subarray(12))
