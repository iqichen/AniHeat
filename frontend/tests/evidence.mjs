// Node 22.18+ from frontend: node --test tests/evidence.mjs
import assert from "node:assert/strict"
import test from "node:test"
import { emptyReason, postedOn, rankChange, videoSummary } from "../src/features/ranking/evidence.ts"

const clip = (position, contribPct, bvid = "BV" + position) => ({ position, contribPct, bvid })

test("top shares use the full score without rescaling or counting extra items", () => {
  const { clips, total, ranked } = videoSummary([
    clip(1, .097935813331989), clip(2, .052725221887999024), clip(3, .051615898903502294), clip(4, .04)
  ])
  assert.equal(clips.length, 3)
  assert.equal(ranked, true)
  assert.equal((total * 100).toFixed(1), "20.2")
  assert.equal((clips[0].share * 100).toFixed(1), "9.8")
  assert.equal(videoSummary([clip(1, .22)]).total, .22)
})

test("legacy or damaged evidence never implies a zero or a complete set", () => {
  for (const input of [undefined, null, {}, [], [null, {}, { bvid: " " }]]) {
    assert.deepEqual(videoSummary(input), { clips: [], total: null, ranked: false })
  }
  for (const value of [undefined, null, NaN, -1, 22]) {
    const result = videoSummary([clip(1, .22), clip(2, value)])
    assert.equal(result.clips[1].share, null)
    assert.equal(result.total, null)
  }
  assert.equal(videoSummary([clip(1, .8), clip(2, .3)]).total, null)
  assert.equal(videoSummary([clip(1, 1.0000000000000002)]).total, 1)
})

test("duplicate and broken links cannot inflate contribution or replace first place", () => {
  const { clips, total, ranked } = videoSummary([
    clip(1, .8, "../"), clip(2, .1, " BV2 "), clip(3, .1, "BV2")
  ])
  assert.equal(clips.length, 1)
  assert.equal(clips[0].bvid, "BV2")
  assert.equal(clips[0].title, "BV2")
  assert.equal(clips[0].author, "未知")
  assert.equal(total, .1)
  assert.equal(ranked, false)
})

test("publication dates use the board's Beijing day, including long-tail videos", () => {
  assert.equal(postedOn(1797238735), "2026-12-14")
  const midnight = Date.parse("2026-12-19T00:00:00+08:00") / 1000
  assert.equal(postedOn(midnight - 1), "2026-12-18")
  assert.equal(postedOn(midnight), "2026-12-19")
  for (const seconds of [0, -1, null, NaN, undefined, midnight * 1000]) {
    assert.equal(postedOn(seconds), null)
  }
})

test("rank and score can move independently and score percentages are already scaled", () => {
  const flat = rankChange({ rankDelta: 0, scoreChangePct: -7.781595841902722 })
  assert.equal(flat.rankText, "名次持平")
  assert.equal(flat.scoreText, "热度 -7.8%")
  assert.equal(rankChange({ rankDelta: 3 }).rankText, "上升 3 名")
  assert.equal(rankChange({ rankDelta: -2 }).rankText, "下降 2 名")
  assert.equal(rankChange({ scoreChangePct: 4.91 }).scoreText, "热度 +4.9%")
  assert.equal(rankChange({ scoreChangePct: -.01 }).scoreText, "热度微降（<0.1%）")
  assert.equal(rankChange({ scoreChangePct: .01 }).scoreText, "热度微升（<0.1%）")
  assert.equal(rankChange({ scoreChangePct: 0 }).scoreText, "热度 0.0%")
  assert.equal(rankChange({ flags: ["NEW"] }).rankText, "新上榜")
  assert.equal(rankChange({ rankDelta: null }).rankText, null)
  assert.equal(rankChange({ scoreChangePct: Infinity }).scoreText, null)
})

test("no samples, no retained links, zero score and derived character scores are distinct", () => {
  assert.match(emptyReason({ videoCount: 0, score: 0 }), /未收录/)
  assert.match(emptyReason({ videoCount: 10, score: 2 }), /未保留/)
  assert.match(emptyReason({ videoCount: 16, score: 0 }), /没有计入热度/)
  assert.match(emptyReason({ videoCount: 0, score: 20, charId: 1 }), /独立投稿/)
  assert.match(emptyReason({}), /未保留/)
})
