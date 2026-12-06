import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const noticeFile = 'third-party-licenses.md'
const require = createRequire(import.meta.url)

function generatedBrowserRuntimeNotices() {
  return {
    name: 'noticepilot-browser-runtime-notices',
    apply: 'build',
    // Vite's license collector skips virtual modules, including both browser runtimes.
    generateBundle: {
      order: 'post',
      handler(_, bundle) {
        const notice = bundle[noticeFile]
        if (notice?.type !== 'asset' || typeof notice.source !== 'string') {
          this.error(`Vite did not generate ${noticeFile}`)
        }
        const vitePackage = require.resolve('vite/package.json')
        const requireFromVite = createRequire(vitePackage)
        const vite = require(vitePackage)
        const rolldown = requireFromVite('rolldown/package.json')
        const viteLicense = readFileSync(join(vitePackage, '../LICENSE.md'), 'utf8')
        const toolingNotices = viteLicense.indexOf('\n# Licenses of bundled dependencies')
        if (toolingNotices === -1) this.error('Unable to identify the Vite core MIT notice')
        const viteCoreLicense = viteLicense.slice(0, toolingNotices).trim()
        const rolldownPackage = requireFromVite.resolve('rolldown/package.json')
        const rolldownLicense = readFileSync(join(rolldownPackage, '../LICENSE'), 'utf8').trim()
        const runtimeNotices = readFileSync(
          new URL(`./licenses/rolldown-${rolldown.version}-third-party.txt`, import.meta.url), 'utf8',
        ).trim()
        notice.source += `\n## vite - ${vite.version} (MIT, generated browser code)\n\n`
          + `${viteCoreLicense.replace(/^# /, '### ')}\n\n`
          + `## rolldown - ${rolldown.version} (MIT, generated browser code)\n\n`
          + `${rolldownLicense}\n\n${runtimeNotices}\n`
        for (const fileName of ['LICENSE', 'licenses/vite-react-template.txt']) {
          this.emitFile({
            type: 'asset',
            fileName,
            source: readFileSync(new URL(`./${fileName}`, import.meta.url)),
          })
        }
      },
    },
  }
}

export default defineConfig({
  plugins: [react(), generatedBrowserRuntimeNotices()],
  build: {
    license: { fileName: noticeFile },
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:3001',
      '/subscription-feeds': 'http://127.0.0.1:3001',
      '/calendar': 'http://127.0.0.1:3001',
    },
  },
})
