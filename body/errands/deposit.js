// Putting what he gathered into the storage chest, and taking building blocks out of it.

const { Vec3 } = require('vec3')
const steve = require('../steve')
const { become } = require('../activity')
const { walkWithinReach } = require('../moving')
const { sleep, withTimeout } = require('../util')

const SETTLE_MS = 600 // for the server to confirm the clicks: what he "has" before that is only a guess
const { CONTAINERS, have } = require('../world')

const WALK_TO_CHEST = 48 // further than this he doesn't walk: the brain hops him over (a loaded chunk isn't near)

// The chest is "far" when it isn't loaded near him, or loaded but a long walk away (a chest 300
// blocks off counted as near, and he was hopped back mid-withdrawal).
function tooFar (pos) {
  const block = steve.bot.blockAt(pos)
  return !block || steve.bot.entity.position.distanceTo(pos) > WALK_TO_CHEST
}

// Put Steve's stacks of these items into the chest (or barrel) at x, y, z; with `limit`
// ({item: n}), no more than n of that item (blocks for a build that came from the chest go back).
async function deposit (msg) {
  const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
  if (tooFar(pos)) return { ok: false, reason: 'far', message: 'the storage chest is too far away' }
  const block = steve.bot.blockAt(pos)
  if (!CONTAINERS.has(block.name)) return { ok: false, message: `the storage chest is gone (there's ${block.name.replace(/_/g, ' ')} there now)` }
  become('idle')
  try {
    await walkWithinReach(pos)
  } catch (err) {
    return { ok: false, reason: 'far', message: "couldn't walk to the storage chest" }
  }
  const before = Object.fromEntries((msg.items || []).map((n) => [n, have(n)]))
  const box = await withTimeout(steve.bot.openContainer(steve.bot.blockAt(pos)), 5000)
  try {
    for (const name of msg.items || []) {
      const item = steve.bot.registry.itemsByName[name]
      if (!item || !before[name]) continue
      try {
        await box.deposit(item.id, null, Math.min(before[name], msg.limit?.[name] ?? before[name]))
      } catch (err) { /* chest full: keep the rest */ }
    }
    await sleep(SETTLE_MS) // for the server to take them before he moves on (or is hopped away)
  } finally {
    box.close()
  }
  const stored = {}
  const left = {}
  for (const [name, n] of Object.entries(before)) {
    if (n - have(name) > 0) stored[name] = n - have(name)
    if (have(name) > 0) left[name] = have(name)
  }
  const list = (o) => Object.entries(o).map(([n, c]) => `${c} ${n.replace(/_/g, ' ')}`).join(', ')
  if (!Object.keys(stored).length) return { ok: false, message: 'the storage chest is full', stored, left }
  return { ok: true, message: `put ${list(stored)} in the storage chest` + (Object.keys(left).length ? `; it's full, so Steve still has ${list(left)}` : ''), stored, left }
}

// Take up to `count` of `item` from the chest at x, y, z (blocks for a build). Never anything else.
// -> {ok, took, message}; reason "far" when the chest isn't loaded near him.
async function withdraw ({ x, y, z, item, count }) {
  const pos = new Vec3(Math.floor(x), Math.floor(y), Math.floor(z))
  if (tooFar(pos)) return { ok: false, reason: 'far', took: 0, message: 'the storage chest is too far away' }
  const block = steve.bot.blockAt(pos)
  if (!CONTAINERS.has(block.name)) return { ok: false, took: 0, message: `the storage chest is gone (there's ${block.name.replace(/_/g, ' ')} there now)` }
  const id = steve.bot.registry.itemsByName[item]?.id
  if (id === undefined) return { ok: false, took: 0, message: `${item} isn't an item` }
  become('idle')
  try {
    await walkWithinReach(pos)
  } catch (err) {
    return { ok: false, took: 0, message: "couldn't walk to the storage chest" }
  }
  const before = have(item)
  const box = await withTimeout(steve.bot.openContainer(steve.bot.blockAt(pos)), 5000)
  try {
    const there = box.containerItems().filter((i) => i.type === id).reduce((n, i) => n + i.count, 0)
    const n = Math.min(Number(count) || 0, there)
    if (n > 0) await box.withdraw(id, null, n)
    await sleep(SETTLE_MS) // before closing: hopped away too soon, the server ignored the clicks
  } catch (err) {
    console.log(`[body] couldn't take ${item} from the storage chest: ${err.message}`)
  } finally {
    box.close()
  }
  await sleep(SETTLE_MS / 2)
  const took = Math.max(0, have(item) - before)
  console.log(`[body] took ${took} ${item} from the storage chest`)
  return { ok: took > 0, took, message: took ? `took ${took} ${item.replace(/_/g, ' ')} from the storage chest` : `the storage chest has no ${item.replace(/_/g, ' ')}` }
}

module.exports = { deposit, withdraw }
