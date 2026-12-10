/// <reference types="vitest/config" />
import { createHash } from 'node:crypto'
import { existsSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import {
  STATIC_IMAGE_HASH_LENGTH,
  applyQuotedStaticVersions,
} from './src/staticImageUrl.ts'

// Bundle the repository README (which leads with the Acknowledgments section)
// into the web app as `virtual:readme`, so the About page can render it from a
// single source of truth. Reading the file directly in the plugin (rather than a
// cross-root `?raw` import) avoids Vite's `server.fs.allow` sandbox, which would
// otherwise reject the README that lives above the web-app root -- and it works
// identically for dev, production build, and vitest since all share this config.
// Packaged images keep their filenames across builds. Hash the bytes so the
// URL the client requests changes when the file does, which is the cache key
// for the year-long immutable response. /screen.jpg is not in this set: the
// board rewrites it in place.
function packagedImageVersions(): Record<string, string> {
  const publicDir = fileURLToPath(new URL('./public', import.meta.url))
  const versions: Record<string, string> = {}
  for (const folder of ['icons', 'images']) {
    const directory = join(publicDir, folder)
    for (const name of readdirSync(directory)) {
      const fullPath = join(directory, name)
      if (!statSync(fullPath).isFile()) continue
      versions[`/${folder}/${name}`] = createHash('sha256')
        .update(readFileSync(fullPath))
        .digest('hex')
        .slice(0, STATIC_IMAGE_HASH_LENGTH)
    }
  }
  const logoPath = fileURLToPath(new URL('../resources/knight_logo.png', import.meta.url))
  versions['/logo'] = createHash('sha256')
    .update(readFileSync(logoPath))
    .digest('hex')
    .slice(0, STATIC_IMAGE_HASH_LENGTH)
  return versions
}

function versionStaticImages(versions: Record<string, string>): Plugin {
  const virtualId = 'virtual:static-image-versions'
  const resolvedId = `\0${virtualId}`
  let outDir = ''
  return {
    name: 'version-static-images',
    configResolved(config) {
      outDir = join(config.root, config.build.outDir)
    },
    resolveId(id) {
      return id === virtualId ? resolvedId : null
    },
    load(id) {
      if (id !== resolvedId) return null
      return `export const staticImageVersions = ${JSON.stringify(versions)};`
    },
    transformIndexHtml(html) {
      return applyQuotedStaticVersions(html, versions)
    },
    // manifest.json and sw.js are copied from public/ unchanged. Rewrite them
    // after that copy so the precache list and the installed PWA icons request
    // the same versioned URLs the page does.
    closeBundle() {
      for (const name of ['manifest.json', 'sw.js']) {
        const filePath = join(outDir, name)
        if (!existsSync(filePath)) continue
        writeFileSync(filePath, applyQuotedStaticVersions(readFileSync(filePath, 'utf-8'), versions))
      }
    },
  }
}

function bundleReadme(): Plugin {
  const virtualId = 'virtual:readme'
  const resolvedId = `\0${virtualId}`
  // README.md sits three levels above web-app: web-app -> universalchess -> src -> repo root.
  const readmeUrl = new URL('../../../README.md', import.meta.url)
  return {
    name: 'bundle-readme',
    resolveId(id) {
      return id === virtualId ? resolvedId : null
    },
    load(id) {
      if (id !== resolvedId) return null
      const content = readFileSync(fileURLToPath(readmeUrl), 'utf-8')
      return `export default ${JSON.stringify(content)}`
    },
  }
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // Load env vars from .env files
  const env = loadEnv(mode, process.cwd(), '')
  
  // API target from VITE_API_URL environment variable or default
  // For local dev, run: VITE_API_URL=http://localhost:5000 npm run dev
  // Or use: ./scripts/run-react.sh --api http://localhost:5000
  // For production builds (served by Flask), leave empty to use relative paths
  const isProduction = mode === 'production'
  const apiTarget = isProduction 
    ? ''  // Empty = use relative paths (same origin as Flask)
    : (env.VITE_API_URL || process.env.VITE_API_URL || 'http://dgt.local')
  
  if (!isProduction) {
    console.log(`[Vite] Proxying API calls to: ${apiTarget}`)
  }

  // One proxied path. The board refuses a write whose Origin names another
  // host, and the page's origin here is the dev server, so Origin is rewritten
  // to the board's along with Host.
  const toBoard = () => ({
    target: apiTarget,
    changeOrigin: true,
    headers: { origin: apiTarget },
  })
  
  return {
    plugins: [react(), bundleReadme(), versionStaticImages(packagedImageVersions())],
    define: {
      // Make the API target available to the client at runtime
      '__API_TARGET__': JSON.stringify(apiTarget),
    },
    server: {
      port: 3000,
      // Disable caching in dev mode unless VITE_ENABLE_CACHE is set
      // Use --cache flag with run-react.sh to enable caching for testing
      headers: env.VITE_ENABLE_CACHE ? {} : {
        'Cache-Control': 'no-store, no-cache, must-revalidate, proxy-revalidate, max-age=0',
      },
      proxy: {
        // Proxy API calls to backend
        '/api': toBoard(),
        '/events': toBoard(),
        // MJPEG board feed embedded by the Board Control page. Without this the
        // dev server would answer /video with the SPA shell, leaving the feed
        // blank; in production Flask serves it same-origin.
        '/video': toBoard(),
        // E-paper snapshot reloaded by the Board Control page on each
        // epaper_changed SSE event. Without this the dev server would answer
        // /screen.jpg with the SPA shell instead of the image.
        '/screen.jpg': toBoard(),
        '/fen': toBoard(),
        '/getgames': toBoard(),
        '/getpgn': toBoard(),
        '/deletegame': toBoard(),
        '/analyse': toBoard(),
        // Static assets from Flask
        '/static': toBoard(),
        '/logo': toBoard(),
        '/piece': toBoard(),
        '/resources': toBoard(),
      },
    },
    build: {
      outDir: 'dist',
      sourcemap: true,
      // The browsers Vite 7 built for. Vite 8's default starts at Safari 16.4,
      // and its CSS minifier then writes width media queries in range syntax
      // ((width>=1024px)), which older Safari treats as never matching, so
      // phones on iOS 16.0-16.3 would lose the responsive layout.
      target: ['chrome107', 'edge107', 'firefox104', 'safari16'],
    },
    test: {
      // Initialize i18next once per test worker so rendered components resolve
      // translations (English by default) rather than raw keys. Per-file
      // `@vitest-environment jsdom` directives still select the DOM environment
      // where a test needs it.
      setupFiles: ['./src/test/i18nSetup.ts'],
      // Node 25+ defines a global localStorage that is undefined without
      // --localstorage-file and shadows jsdom's, so components that read it
      // throw under test.
      execArgv: ['--no-experimental-webstorage'],
    },
  }
})
