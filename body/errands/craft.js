// Crafting at a table, making the parts too (logs -> planks -> sticks).

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { become } = require('../activity')
const { withTimeout } = require('../util')
const { have } = require('../world')

const CRAFT_RADIUS = 32 // a crafting table "nearby"
const CRAFT_DEPTH = 3 // pickaxe <- sticks <- planks <- logs

// Make `count` of this item at the table, crafting missing parts first. True if he has them now.
async function craftWithParts (name, count, table, depth) {
  const item = steve.bot.registry.itemsByName[name]
  if (!item) return false
  if (have(name) >= count) return true
  const ready = steve.bot.recipesFor(item.id, null, count - have(name), table)
  if (ready.length) {
    const r = ready[0]
    await steve.bot.craft(r, Math.ceil((count - have(name)) / r.result.count), table)
    return have(name) >= count
  }
  if (depth <= 0) return false
  // No recipe he has everything for: try each way to make it, making what's missing for it first.
  for (const r of steve.bot.recipesAll(item.id, null, table)) {
    const times = Math.ceil((count - have(name)) / r.result.count)
    const needs = r.delta.filter((d) => d.count < 0).map((d) => ({ name: steve.bot.registry.items[d.id]?.name, n: -d.count * times }))
    if (needs.some((d) => !d.name)) continue
    let ok = true
    for (const d of needs) {
      if (!await craftWithParts(d.name, d.n, table, depth - 1)) { ok = false; break }
    }
    if (!ok) continue
    const now = steve.bot.recipesFor(item.id, null, count - have(name), table)
    if (now.length) {
      await steve.bot.craft(now[0], Math.ceil((count - have(name)) / now[0].result.count), table)
      if (have(name) >= count) return true
    }
  }
  return have(name) >= count
}

async function craft (msg) {
  let table
  if (msg.x !== undefined) {
    table = steve.bot.blockAt(new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z)))
    if (!table) return { ok: false, reason: 'far', message: 'the crafting table is too far away' }
    if (table.name !== 'crafting_table') return { ok: false, reason: 'no_table', message: 'the crafting table is gone' }
  } else {
    table = steve.bot.findBlock({ matching: steve.bot.registry.blocksByName.crafting_table.id, maxDistance: CRAFT_RADIUS })
    if (!table) return { ok: false, reason: 'no_table', message: 'there is no crafting table nearby' }
  }
  const where = { x: table.position.x, y: table.position.y, z: table.position.z }
  become('idle')
  try {
    await withTimeout(steve.bot.pathfinder.goto(new goals.GoalLookAtBlock(table.position, steve.bot.world, { reach: 4 })), 30000)
  } catch (err) {
    return { ok: false, reason: 'far', message: "couldn't walk to the crafting table", table: where }
  }
  table = steve.bot.blockAt(table.position)
  for (const name of msg.items || []) {
    try {
      if (await craftWithParts(name, 1, table, CRAFT_DEPTH)) {
        console.log(`[body] crafted ${name}`)
        return { ok: true, item: name, message: `made a ${name.replace(/_/g, ' ')} at the crafting table`, table: where }
      }
    } catch (err) {
      console.log(`[body] crafting ${name} failed: ${err.message}`)
    }
  }
  return { ok: false, reason: 'missing', message: "hasn't got the materials", table: where }
}

module.exports = { craft }
