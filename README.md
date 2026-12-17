# AI model registry

Change a provider's model ID once in [models.json](models.json). Running Python
and Node apps fetch the latest public GitHub Release at startup and every five
minutes. Each app controls its provider, tier, credentials and SDK. The registry
contains public IDs only. No packages or dedicated service are required.

## Try it locally

Use Python 3.10+ and Node.js 22+. From this checkout on Linux or macOS:

```sh
python3 model_registry.py
node model_registry.mjs
python3 -m unittest discover -s tests -v
echo 'anthropic balanced' | python3 -m examples.pilot
echo 'anthropic balanced' | node examples/pilot.mjs
```

The examples simulate provider calls. Run either command without the echo
pipeline to enter multiple requests. Set MODELS_URL and MODELS_CACHE to test
a release with a persistent cache. The integration test hosts a temporary local
endpoint and drives both processes through refresh, failure, restart and rollback.

## Connect another project

Commit the submodule and deploy once.
Ensure the build includes the submodule files and the process can follow
GitHub's HTTPS redirects to release assets.

```sh
git submodule add https://github.com/eyalRR/ai-model-registry.git ai_models
git submodule update --init --recursive
export MODELS_URL=https://github.com/eyalRR/ai-model-registry/releases/latest/download/models.json
```

Create one registry per process. Use a writable cache path on persistent
storage, separate for each application and environment. Resolve the model
**inside each request**. These snippets assume an existing Anthropic client.

### Python

```python
import os
from ai_models.model_registry import Registry

registry = Registry(os.environ["MODELS_URL"], cache=".cache/models.json")

def reply(client, messages):
    model = registry.model("anthropic", "balanced")
    return client.messages.create(model=model, messages=messages, max_tokens=512)
```

### JavaScript (Node ESM)

```js
import { createRegistry } from './ai_models/model_registry.mjs'

const registry = await createRegistry({
  url: process.env.MODELS_URL, cache: '.cache/models.json'
})

export function reply(client, messages) {
  const model = registry.model('anthropic', 'balanced')
  return client.messages.create({ model, messages, max_tokens: 512 })
}
```

The Node client imports models.json instead of reading it from disk, so it
also works when bundled to ESM or CommonJS (for example Netlify Functions).
Call registry.close() on shutdown to stop polling. Python uses interval=300
and timeout=5 in seconds (socket timeout). Node uses intervalMs=300000 and
timeoutMs=5000. Omit the URL for local use. Call registry.refresh() manually
(await it in Node) for an immediate attempt. It returns true on a valid download.
A failed download logs a warning and leaves the last valid registry in memory.
Startup tries the disk cache before relying on the bundled copy. Without a
cache path, updates survive only for the lifetime of the process.

A valid release replaces the complete map. Removing a tier breaks lookups for
that tier. Missing mappings raise an error. An ID can be valid but unavailable
to a specific account. Check access before release and surface the SDK's
model-not-found error with provider, tier and ID as shown in
[Python](examples/pilot.py) and [JavaScript](examples/pilot.mjs).
There is no automatic provider or tier fallback.

## Publish and roll back

1. Use a dedicated public GitHub repository with Actions enabled. Restrict
   release and tag creation to trusted maintainers. Clients trust the URL and
   whoever can publish its latest asset.
2. Edit models.json manually. Schema version 1 requires schema_version and
   providers, plus an optional version. Set version to the tag you will push
   (letters, digits and `._-`, 64 characters maximum); the release fails if
   they differ. Clients expose it as `registry.version` (None or null for a
   release without one), so apps can log which map they use. Provider and tier maps must be nonempty. Keys start with a
   lowercase ASCII letter and allow lowercase letters, digits, underscores
   and hyphens (64 characters maximum). IDs start with an ASCII letter or
   digit and allow letters, digits and `._:/-` (256 characters maximum).
   Use UTF-8 JSON up to 1 MiB. Keep secrets outside the repository.
3. Run the checks above and merge the reviewed change into main. From the
   intended commit, push a fresh tag, for example:

   ```sh
   git tag models-2026-12-17.1
   git push origin models-2026-12-17.1
   ```

4. The workflow checks both clients before publishing models.json as the
   latest release. Check `curl -fsSL "$MODELS_URL"` and observe the next
   request in each app after refresh. Allow for GitHub caching.
5. To roll back, verify the previous ID still works, restore the previous
   mapping with `git restore --source=models-001 -- models.json`, review,
   commit and publish with a **new** tag. Do not move existing tags.

Only data updates propagate automatically. Client code or schema changes
require updating the pinned submodule and redeploying consumers.
