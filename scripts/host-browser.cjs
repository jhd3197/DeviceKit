const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const puppeteer = require(path.resolve(__dirname, '../frontend/node_modules/puppeteer-core'))

async function main() {
  const home = path.resolve(process.argv[2])
  const config = JSON.parse(fs.readFileSync(path.join(home, 'install.json'), 'utf8'))
  const origin = 'http://127.0.0.1:' + config.port
  const status = await (await fetch(origin + '/_devicekit/status')).json()
  assert.equal(status.instance, config.instance)
  const history = await (await fetch(origin + '/api/automations/runs?limit=100')).json()
  const run = history.runs.find(row => row.status === 'completed' && row.automation_name.toLowerCase().includes('worker'))
  assert.ok(run, 'The installed worker check must have completed')
  const browser = await puppeteer.launch({headless: true, executablePath: process.env.CHROME_PATH ||
    'C:/Program Files/Google/Chrome/Application/chrome.exe'})
  try {
    const page = await browser.newPage()
    await page.setRequestInterception(true)
    const failures = []
    const observed = new Set()
    page.on('request', request => {
      const url = new URL(request.url())
      if (['http:', 'https:'].includes(url.protocol) && url.origin !== origin) {
        if (['xhr','fetch','eventsource'].includes(request.resourceType())) failures.push('API on a different origin')
        return request.abort()
      }
      return request.continue()
    })
    page.on('pageerror', error => failures.push(error.message))
    page.on('response', response => {
      const url = new URL(response.url())
      if (response.status() === 200) observed.add(url.pathname)
    })
    const receiptUrl = origin + '/automations/runs/' + run.id
    if (process.argv[3]) assert.equal(process.argv[3], receiptUrl)
    await page.goto(receiptUrl, {waitUntil:'domcontentloaded'})
    await page.waitForFunction(() => /completed/i.test(document.body.innerText) && /worker/i.test(document.body.innerText))
    await page.reload({waitUntil:'domcontentloaded'})
    await page.waitForFunction(() => /completed/i.test(document.body.innerText) && /worker/i.test(document.body.innerText))
    assert.ok(observed.has('/api/automations/runs/' + run.id))
    await page.goto(origin + '/settings/about', {waitUntil: 'domcontentloaded'})
    await page.waitForFunction(version => document.body.innerText.includes(version), {}, config.current.version)
    // Only the temporary first-open fixture should change a saved preference.
    if (process.argv.includes('--fresh-settings')) {
      await page.click('.settings-nav a[href="/settings/general"]')
      await page.waitForSelector('#device-timeout')
      assert.equal(await page.$eval('#device-timeout', input => input.value), '30')
      await page.click('#device-timeout', {clickCount: 3})
      await page.keyboard.type('45')
      await page.click('.settings-footer .primary')
      await page.waitForFunction(() => document.body.innerText.includes('Changes saved'))
      await page.reload({waitUntil:'domcontentloaded'})
      await page.waitForSelector('#device-timeout')
      assert.equal(await page.$eval('#device-timeout', input => input.value), '45')
      await page.click('#device-timeout', {clickCount: 3})
      await page.keyboard.type('30')
      await page.click('.settings-footer .primary')
      await page.waitForFunction(() => document.body.innerText.includes('Changes saved'))
    }
    assert.deepEqual(failures, [])
    console.log('Installed dashboard checks passed.')
  } finally {
    await browser.close()
  }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
