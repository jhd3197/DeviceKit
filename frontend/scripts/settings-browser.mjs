// Run from frontend with node scripts/settings-browser.mjs. Uses the local mock API.
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { createServer } from 'vite'
import puppeteer from 'puppeteer-core'

const executablePath = process.env.CHROME_PATH || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium',
].find(existsSync)
const server = await createServer({ mode: 'mock', server: { host: '127.0.0.1', port: 0 } })
let browser
try {
  await server.listen()
  browser = await puppeteer.launch({ headless: true, executablePath })
  const page = await browser.newPage()
  page.setDefaultTimeout(10000)
  const errors = []
  page.on('pageerror', error => { errors.push(error.message); console.error(error.message) })
  const wait = selector => page.waitForSelector(selector, { visible: true })
  const shot = async name => {
    await new Promise(resolve => setTimeout(resolve, 220))
    if (process.env.SETTINGS_SHOTS) await page.screenshot({ path: process.env.SETTINGS_SHOTS + '/' + name + '.png' })
  }
  const nav = tab => page.click('.settings-nav a[href="/settings/' + tab + '"]')
  const save = () => page.click('.settings-footer .primary')
  const status = message => page.waitForFunction(expected =>
    document.querySelector('.settings-footer [role=status]')?.textContent === expected, {}, message)
  const saved = () => status('Changes saved')
  const discard = () => page.click('.settings-footer button:not(.primary)')
  await page.setViewport({ width: 1366, height: 850 })
  await page.goto(server.resolvedUrls.local[0] + 'settings', { waitUntil: 'networkidle2' })
  await wait('#instance-name')
  await shot('general')
  await page.type('#instance-name', ' Lab')
  await status('Unsaved changes')
  await nav('streaming')
  await wait('dialog[open]')
  await page.keyboard.press('Escape')
  await page.waitForSelector('dialog', { hidden: true })
  assert.equal(await page.$eval('#instance-name', el => el.value), 'DeviceKit Lab')
  await page.evaluate(() => {
    const fetch = window.fetch
    window.patches = []
    window.fetch = (url, init) => {
      if (url.endsWith('/settings') && init?.method === 'PUT') {
        window.patches.push(JSON.parse(init.body))
        if (window.patches.length === 1) return Promise.resolve(Response.json({ error: 'Test failure' }, { status: 400 }))
      }
      return fetch(url, init)
    }
  })
  await page.click('#device-timeout', { clickCount: 3 })
  await page.keyboard.type('301')
  await save()
  assert.equal(await page.evaluate(() => window.patches.length), 0)
  await page.click('#device-timeout', { clickCount: 3 })
  await page.keyboard.type('30')
  await save()
  await wait('.settings-footer [role=alert]')
  await save()
  await saved()
  assert.deepEqual(await page.evaluate(() => window.patches[1]), { 'general.instance_name': 'DeviceKit Lab' })
  await page.click('.settings-search input')
  await page.keyboard.type('jpeg')
  await wait('.settings-results a[href$="setting:stream-quality"]')
  await page.keyboard.press('Enter')
  await page.waitForFunction(() => location.pathname === '/settings/streaming')
  await wait('#stream-quality')
  assert.ok(page.url().endsWith('/settings/streaming?focus=setting:stream-quality'))
  await page.focus('#stream-fps')
  await page.keyboard.press('ArrowUp')
  await status('Unsaved changes')
  assert.equal(await page.$eval('#stream-fps', el => el.valueAsNumber), 11)
  // A blocked history traversal stays on this page. Wait for the dialog itself.
  await page.evaluate(() => history.back())
  await wait('dialog[open]')
  await page.click('dialog button:last-child')
  await wait('#instance-name')
  await nav('appearance')
  await wait('[data-setting-id="theme-mode"]')
  await page.click('[data-setting-id="theme-mode"] button:nth-child(2)')
  await wait('html[data-theme="light"]')
  await shot('appearance')
  await discard()
  await wait('html[data-theme="dark"]')
  await page.click('[title="Ocean"]')
  await save()
  await saved()
  assert.deepEqual(await page.evaluate(() => window.patches.at(-1)), { 'appearance.accent': '#0ea5e9' })
  await nav('ai')
  await wait('[data-setting-id="ai-provider-keys"] button')
  await page.click('[data-setting-id="ai-provider-keys"] button')
  await page.type('#ANTHROPIC_API_KEY', 'demo-key')
  await save()
  await saved()
  assert.deepEqual(await page.evaluate(() => window.patches.at(-1)), { 'ai.provider_keys': { ANTHROPIC_API_KEY: 'demo-key' } })
  await page.type('#ai-default-model', 'demo/model')
  await save()
  await saved()
  assert.deepEqual(await page.evaluate(() => window.patches.at(-1)), { 'ai.default_model': 'demo/model' })
  await nav('api')
  await wait('#api-key')
  await page.type('#api-key', 'mock-browser-key')
  await save()
  await saved()
  assert.equal(await page.evaluate(async () => {
    const { api } = await import('/src/api.js')
    const original = window.fetch
    let key
    window.fetch = (url, init) => { key = init.headers['X-API-Key']; return original(url, init) }
    await api.getHealth()
    window.fetch = original
    return key
  }), 'mock-browser-key')
  const tabs = await page.$$eval('.settings-nav a', links => links.map(a => a.pathname.split('/').pop()))
  assert.ok(tabs.includes('audit'))
  await page.setViewport({ width: 390, height: 800 })
  for (const id of tabs) {
    await page.select('.settings-picker', id)
    await page.waitForFunction(t => location.pathname.endsWith('/' + t), {}, id)
    await wait('#settings-title')
    await new Promise(resolve => setTimeout(resolve, 100))
    const overflow = await page.evaluate(() => [...document.querySelectorAll('body, .settings-top, .settings-scroll, .settings-footer')]
      .filter(el => el.scrollWidth > el.clientWidth + 1).map(el => [el.className, el.scrollWidth, el.clientWidth]))
    if (overflow.length) errors.push({ id, overflow })
    if (['general', 'ai', 'appearance'].includes(id)) await shot('mobile-' + id)
  }
  assert.deepEqual(errors, [])
  await page.click('.settings-back')
  await wait('aside')
  console.log('Passed settings search, save, retry, discard, navigation and ' + tabs.length + ' mobile sections.')
} finally {
  await browser?.close()
  await server.close()
}
