// Putting what he gathered into the storage chest.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { become } = require('../activity')
const { withTimeout } = require('../util')
const { CONTAINERS, have } = require('../world')

// Put Steve's stacks of these items into the chest (or barrel) at x, y, z.
async function deposit (msg) {
  const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
  const block = steve.bot.blockAt(pos)
  if (!block) return { ok: false, reason: 'far', message: 'the storage chest is too far away' }
  if (!CONTAINERS.has(block.name)) return { ok: false, message: `the storage chest is gone (there's ${block.name.replace(/_/g, ' ')} there now)` }
  become('idle')
  try {
    await withTimeout(steve.bot.pathfinder.goto(new goals.GoalLookAtBlock(pos, steve.bot.world, { reach: 4 })), 30000)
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
        await box.deposit(item.id, null, before[name])
      } catch (err) { /* chest full: keep the rest */ }
    }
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

module.exports = { deposit }
