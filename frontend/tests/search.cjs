// Optional headless check with local Chrome. Requires playwright-core, no API server.
// From frontend, use "npm install --no-save --package-lock=false playwright-core"
// then "node tests/search.cjs [build-directory]" after a Vite build.
const assert = require("node:assert/strict")
const test = require("node:test")
const { resolve } = require("node:path")
const { chromium } = require("playwright-core")

const dir = resolve(process.argv[2] || "dist")
const rows = (count, row) => Array.from({ length: count }, (_, i) => row(i + 1))
const anime = id => ({ animeId: id, bgmId: id, nameCn: "作品 " + id, season: "2025-10" })

function api({ pathname, searchParams: params }) {
  if (pathname === "/api/search") {
    const q = params.get("q")
    const count = Number(params.get("limit"))
    if (/^\d+$/.test(q)) return { anime: [anime(Number(q))], characters: [], ips: [] }
    return {
      anime: rows(count, anime),
      characters: rows(count, charId => ({ charId, nameCn: "角色 " + charId })),
      ips: rows(count, id => ({ ipId: "bgm:" + id, nameCn: "系列 " + id }))
    }
  }
  if (pathname === "/api/aura/stage") return {
    period: "weekly", hasWeekly: true, season: "2025-10", seasons: ["2025-10"], boardId: 1,
    top15: { anime: [], male: [], female: [] }
  }
  if (pathname.startsWith("/api/anime/")) return {
    anime: anime(Number(pathname.split("/").at(-1))), forecastState: "unavailable",
    heatHistory: [], ipHistory: [], characterRanks: [], topVideos: [], peers: []
  }
  if (pathname === "/api/heat/trend") return { rows: [{ ...anime(2), rank: 1, score: 275 }] }
  if (pathname === "/api/heat/seasons") return { seasons: [{ season: "2025-10" }] }
  if (pathname === "/api/heat/hall") return { champions: [], hall: [] }
  if (pathname === "/api/curve/list") return { items: [], total: 0, model: {} }
  return {}
}

test("global search on small screens", async t => {
  const browser = await chromium.launch({ channel: "chrome" })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 320, height: 568 }, isMobile: true, hasTouch: true })
  page.setDefaultTimeout(5000)
  const errors = []
  page.on("pageerror", err => errors.push(err.message))
  const gate = Promise.withResolvers()
  await page.route("**/*", async route => {
    const url = new URL(route.request().url())
    if (url.origin !== "http://localhost") return route.abort()
    if (url.pathname.startsWith("/api/")) {
      if (url.searchParams.get("q") === "99") await gate.promise
      return route.fulfill({ json: api(url) })
    }
    return route.fulfill({ path: resolve(dir, url.pathname.slice(1) || "index.html") })
  })
  const search = page.locator('button[aria-label="全局搜索"]')
  const input = page.locator(".global-search input")
  const group = page.locator(".search-groups button")
  const hits = page.locator(".search-hit")
  const results = page.locator(".search-results")
  const close = page.locator(".search-drop-close")
  const waitForY = y => page.waitForFunction(y =>
    document.querySelector(".search-results")?.scrollTop === y, y)
  async function scrollDown() {
    await hits.nth(6).waitFor()
    await results.evaluate(el => new Promise(resolve => {
      if (el.scrollTop === 300) return resolve()
      el.addEventListener("scroll", () => resolve(), { once: true })
      el.scrollTop = 300
    }))
    await waitForY(300)
  }

  await page.goto("http://localhost/#/")
  await search.click()
  await t.test("Enter before debounce submits only the current value", async () => {
    await input.fill("4321")
    await input.press("Enter")
    await page.waitForURL("**/#/anime/4321")
    await page.locator(".profile-actions button").first().click()
    assert.equal(await input.inputValue(), "4321")
    const pending = page.waitForRequest(req => req.url().includes("search?q=99&"))
    await input.fill("99")
    await input.press("Enter")
    await pending
    await input.fill("109")
    gate.resolve()
    await input.dispatchEvent("keydown", { key: "Enter", isComposing: true })
    await page.locator('.search-hit[href="#/anime/109"]').waitFor()
    assert.equal(page.url(), "http://localhost/#/")
  })
  await t.test("details, character sheet and related works return to the same result", async () => {
    await input.fill("测试")
    await scrollDown()
    assert.ok((await close.boundingBox()).y >= 0)
    await hits.nth(6).click()
    await page.locator(".profile-actions button").first().click()
    await waitForY(300)
    await group.nth(1).click()
    await scrollDown()
    await hits.nth(6).click()
    await page.locator(".character-sheet .icon").click()
    await waitForY(300)
    await group.nth(2).click()
    await scrollDown()
    await hits.nth(6).click()
    await page.locator(".search-return").first().click()
    await waitForY(300)
  })
  await t.test("showing more keeps the list in place, new terms reset it", async () => {
    await group.first().click()
    await page.locator(".search-return").click()
    await hits.nth(15).waitFor()
    assert.ok(await results.evaluate(el => el.scrollTop > 0))
    await input.fill("新关键字")
    await hits.nth(6).waitFor()
    await waitForY(0)
    await close.click()
  })
  await t.test("all three entry points keep independent history", async () => {
    for (const path of ["/sequel", "/discover"]) {
      await page.locator('nav a[href="#' + path + '"]').click()
      await search.click()
      assert.equal(await input.inputValue(), "")
      await input.fill("测试")
      await scrollDown()
      await hits.nth(6).click()
      await page.locator(".profile-hero").waitFor()
      await page.goBack()
      await waitForY(300)
      await close.click()
    }
  })
  assert.deepEqual(errors, [])
})
