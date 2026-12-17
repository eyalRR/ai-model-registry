import { randomUUID } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { mkdir, rename, rm, writeFile } from 'node:fs/promises'
import { dirname, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
// Imported rather than read from disk, so bundlers (e.g. Netlify Functions)
// embed it in the output and the client works without the file next to it.
import bundled from './models.json' with { type: 'json' }

// Undefined once bundled to CommonJS, where import.meta is empty.
const self = import.meta.url
const name = /^[a-z][a-z0-9_-]{0,63}$/
const id = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$/
const label = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/
const limit = 1024 * 1024
const record = x => x && typeof x === 'object' && !Array.isArray(x) && Object.keys(x).length

export function validate(data) {
  // version is optional, so older releases without it stay valid.
  const versioned = Boolean(data) && Object.hasOwn(data, 'version')
  if (record(data) !== 2 + versioned || data.schema_version !== 1 || !record(data.providers))
    throw new Error('Expected registry schema version 1 with providers')
  if (versioned && (typeof data.version !== 'string' || !label.test(data.version)))
    throw new Error('Invalid registry version')
  for (const [provider, tiers] of Object.entries(data.providers)) {
    if (!name.test(provider) || !record(tiers)) throw new Error('Invalid provider ' + provider)
    for (const [tier, model] of Object.entries(tiers)) {
      if (!name.test(tier) || typeof model !== 'string' || !id.test(model))
        throw new Error(`Invalid mapping for ${provider}/${tier}`)
    }
  }
  return data
}

export function selectModel(data, provider, tier) {
  const providers = data.providers
  if (!Object.hasOwn(providers, provider) || !Object.hasOwn(providers[provider], tier))
    throw new Error(`No model configured for ${provider}/${tier}`)
  return providers[provider][tier]
}

async function read(stream) {
  const chunks = []
  let size = 0
  for await (const chunk of stream) {
    size += chunk.length
    if (size > limit) throw new Error('Registry too large')
    chunks.push(chunk)
  }
  const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })
  return validate(JSON.parse(decoder.decode(Buffer.concat(chunks))))
}

async function download(url, timeout) {
  const response = await fetch(url, { signal: AbortSignal.timeout(timeout), cache: 'no-store' })
  if (response.status !== 200) {
    await response.body?.cancel()
    throw new Error('HTTP ' + response.status)
  }
  return read(response.body)
}

/**
 * @param {{ url?: string, cache?: string, intervalMs?: number, timeoutMs?: number }} [options]
 * @returns {Promise<{ model(provider: string, tier: string): string, readonly version: string | null,
 *   refresh(): Promise<boolean>, close(): void }>}
 */
export async function createRegistry({ url, cache, intervalMs = 300000, timeoutMs = 5000 } = {}) {
  if (![intervalMs, timeoutMs].every(x => Number.isInteger(x) && x > 0 && x <= 2147483647))
    throw new Error('Expected positive millisecond timers within Node limits')
  let data = validate(structuredClone(bundled))
  if (cache) {
    cache = resolve(cache)
    if (self && relative(cache, fileURLToPath(new URL('./models.json', self))) === '')
      throw new Error('Cache must be separate from models.json')
    try {
      data = await read(createReadStream(cache))
    } catch (error) {
      if (error.code !== 'ENOENT') console.warn('Ignoring invalid cache:', error.message)
    }
  }

  async function update() {
    if (!url) return false
    try {
      data = await download(url, timeoutMs)
    } catch (error) {
      console.warn('Keeping previous registry:', error.message)
      return false
    }
    if (cache) {
      const temp = cache + '.' + randomUUID()
      try {
        await mkdir(dirname(cache), { recursive: true })
        await writeFile(temp, JSON.stringify(data), { flag: 'wx' })
        await rename(temp, cache)
      } catch (error) {
        console.warn('Could not persist registry:', error.message)
        await rm(temp, { force: true }).catch(() => {})
      }
    }
    return true
  }

  let pending
  function refresh() {
    return pending ??= update().finally(() => { pending = undefined })
  }
  await refresh()
  const timer = url && setInterval(refresh, intervalMs).unref()
  return {
    model: (provider, tier) => selectModel(data, provider, tier),
    // The version of the map in use, or null for a release without one.
    get version() { return data.version ?? null },
    refresh,
    close: () => clearInterval(timer)
  }
}

// CLI: node model_registry.mjs [path] validates a release file (default: the bundled copy).
// No top-level await, so the module can also be bundled to CommonJS.
if (self && process.argv[1] && relative(process.argv[1], fileURLToPath(self)) === '') {
  if (process.argv.length > 3) throw new Error('Usage: node model_registry.mjs [path]')
  const path = process.argv[2] ?? fileURLToPath(new URL('./models.json', self))
  read(createReadStream(path)).catch(error => {
    console.error(error.message)
    process.exitCode = 1
  })
}
