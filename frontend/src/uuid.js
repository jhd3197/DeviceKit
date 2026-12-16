export function newUuid() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID()
  // A private LAN HTTP dashboard still has getRandomValues in browsers that
  // restrict randomUUID to HTTPS and loopback.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, n=>n.toString(16).padStart(2,'0')).join('')
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
}
