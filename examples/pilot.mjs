import { createInterface } from 'node:readline'
import { createRegistry } from '../model_registry.mjs'

async function request(registry, provider, tier, send) {
  const model = registry.model(provider, tier)
  try {
    return await send(model)
  } catch (cause) {
    if (cause.code !== 'MODEL_NOT_FOUND') throw cause
    throw new Error(`${provider}/${tier}: model ${model} unavailable`, { cause })
  }
}

function simulate(model) {
  if (model === 'retired') throw Object.assign(new Error(model), { code: 'MODEL_NOT_FOUND' })
  return model
}

const registry = await createRegistry({
  url: process.env.MODELS_URL,
  cache: process.env.MODELS_CACHE,
  intervalMs: Number(process.env.INTERVAL_MS ?? 300000),
  timeoutMs: Number(process.env.TIMEOUT_MS ?? 5000)
})
for await (const line of createInterface({ input: process.stdin })) {
  try {
    console.log(await request(registry, ...line.trim().split(/\s+/), simulate))
  } catch (error) {
    console.log(error.message)
  }
}
registry.close()
