// Trees: every log, top down, then a sapling.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { waitOutFight } = require('../buddy')
const { ERRAND_RADIUS, holdToolFor } = require('./blocks')
const { collectAround } = require('./pickup')
const { mayBreak } = require('./protect')
const { RETREAT_HP } = require('../survival')
const { withTimeout } = require('../util')
const { have, inTree, roomFor } = require('../world')

// Our rule: never leave a floating tree top. So Steve only takes on a tree he can finish from the
// ground (he never climbs or builds pillars), chops it from the top down (if he has to stop, what's
// left is a shorter tree, never a floating top) and then plants a sapling where it stood.
const REACH_LOG = 4.3 // a player reaches 4.5 blocks from the eyes; a little margin
const TREE_MAX_LOGS = 80
const TREE_SPREAD = 8 // blocks from the first log: big oak branches, acacia arms
const SOIL = new Set(['dirt', 'grass_block', 'podzol', 'coarse_dirt', 'rooted_dirt', 'mud', 'moss_block'])
const NEEDS_FOUR = new Set(['dark_oak', 'pale_oak']) // these saplings only grow as a 2x2
const NEAR = [-1, 0, 1].flatMap((dx) => [-1, 0, 1].flatMap((dy) => [-1, 0, 1].map((dz) => [dx, dy, dz])))
  .filter(([dx, dy, dz]) => dx || dy || dz)

// All the logs of the tree this log belongs to (same wood, touching, branches too), or a reason not to.
// A tree turned down still lists the logs found, so the whole of it can be skipped at once.
const TREE_SKIP_MAX = 400 // logs followed to skip a giant in one go
function treeOf (start, e) {
  const first = steve.bot.blockAt(start)
  if (!first) return { why: 'not a tree', logs: [] }
  const wood = first.name
  const logs = []
  const seen = new Set([start.toString()])
  const queue = [start]
  while (queue.length && logs.length < TREE_SKIP_MAX) {
    const pos = queue.shift()
    logs.push(pos)
    for (const [dx, dy, dz] of NEAR) {
      const next = pos.offset(dx, dy, dz)
      const key = next.toString()
      if (seen.has(key) || Math.abs(next.x - start.x) > TREE_SPREAD || Math.abs(next.z - start.z) > TREE_SPREAD) continue
      seen.add(key)
      const b = steve.bot.blockAt(next)
      if (b && b.name === wood) queue.push(next)
    }
  }
  const no = (why) => ({ why, logs })
  if (!inTree(start)) return no('not a tree')
  if (logs.length > TREE_MAX_LOGS) return no('too big')
  if (!logs.every((p) => mayBreak(steve.bot.blockAt(p)))) return no('too close to something built')
  const inLogs = new Set(logs.map((p) => p.toString()))
  logs.sort((a, b) => b.y - a.y) // top first
  const stands = new Map()
  for (const log of logs) {
    const spot = standFor(log, inLogs)
    if (!spot) return no('too tall to reach from the ground')
    stands.set(log.toString(), spot)
  }
  const lowest = logs[logs.length - 1].y
  const base = logs.filter((p) => p.y === lowest && SOIL.has(steve.bot.blockAt(p.offset(0, -1, 0))?.name))
  return { wood, logs, stands, base }
}

// A spot on the ground (not on the tree itself or its leaves) where Steve can stand and reach this log.
function standFor (log, inLogs) {
  const target = log.offset(0.5, 0.5, 0.5)
  let best = null
  for (let dx = -4; dx <= 4; dx++) {
    for (let dz = -4; dz <= 4; dz++) {
      for (let dy = -6; dy <= 1; dy++) {
        const feet = log.offset(dx, dy, dz)
        const d = feet.offset(0.5, 1.62, 0.5).distanceTo(target)
        if (d > REACH_LOG || (best && d >= best.d)) continue
        const below = steve.bot.blockAt(feet.offset(0, -1, 0))
        const body = steve.bot.blockAt(feet)
        const head = steve.bot.blockAt(feet.offset(0, 1, 0))
        if (!below || !body || !head || below.boundingBox !== 'block' || body.boundingBox !== 'empty' || head.boundingBox !== 'empty') continue
        if (below.name.endsWith('_leaves') || inLogs.has(below.position.toString())) continue
        best = { feet, d }
      }
    }
  }
  return best && best.feet
}

// The nearest tree Steve can fell completely. Trees he can't are remembered and skipped whole
// (every log of them), and the search goes on past them: one giant mustn't hide the forest.
const TREE_SEARCH_ROUNDS = 20
function nextTree (e, skip) {
  const ids = [...e.targets].map((n) => steve.bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  for (let round = 0; round < TREE_SEARCH_ROUNDS; round++) {
    const candidates = steve.bot.findBlocks({
      matching: ids,
      useExtraInfo: (block) => !skip.has(block.position.toString()) && mayBreak(block),
      maxDistance: ERRAND_RADIUS,
      count: 12
    })
    if (!candidates.length) return null
    for (const pos of candidates) {
      if (skip.has(pos.toString())) continue // part of a tree already turned down this round
      const tree = treeOf(pos, e)
      if (tree.stands) return tree
      console.log(`[body] leaving the tree at ${pos}: ${tree.why} (${tree.logs.length} logs)`)
      skip.add(pos.toString())
      for (const log of tree.logs) skip.add(log.toString())
    }
  }
  return null
}

async function fellTree (tree, e) {
  for (const log of tree.logs) {
    if (e.stop || steve.errand !== e || steve.bot.health <= RETREAT_HP || !roomFor(tree.wood)) return false
    const block = steve.bot.blockAt(log)
    if (!block || block.name !== tree.wood) continue
    const spot = tree.stands.get(log.toString())
    for (let tries = 0; ; tries++) {
      await waitOutFight()
      if (e.stop || steve.errand !== e || steve.bot.health <= RETREAT_HP) return false
      try {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(spot.x, spot.y, spot.z)), 20000)
        await holdToolFor(steve.bot.blockAt(log))
        await steve.bot.dig(steve.bot.blockAt(log), true)
        e.dug.add(log.toString())
        break
      } catch (err) {
        if (steve.fighting && tries < 5) continue // a mob interrupted him: same log again after the fight
        // Stop here: going on lower down could leave the logs above floating.
        if (!e.stop) console.log(`[body] couldn't finish the ${tree.wood} at ${log}: ${err.message}`)
        return false
      }
    }
  }
  await collectAround(tree.base[0] || tree.logs[tree.logs.length - 1], 8)
  e.trees++
  await plantSapling(tree, e)
  return true
}

// Leaves drop saplings as they decay, but that takes minutes. So Steve breaks the tree's leaves he
// can reach from the ground (natural ones only; they'd decay anyway) until he has enough saplings.
const LEAVES_TRIED = 30
async function shakeLeaves (tree, kind, sapling, need) {
  const leaves = steve.bot.registry.blocksByName[`${kind}_leaves`]
  if (!leaves) return
  const centre = tree.base[0] || tree.logs[tree.logs.length - 1]
  const found = steve.bot.findBlocks({
    point: centre,
    matching: leaves.id,
    useExtraInfo: (b) => String(b.getProperties().persistent) === 'false' && mayBreak(b),
    maxDistance: 7,
    count: 120
  })
  let tried = 0
  const eyes = () => steve.bot.entity.position.offset(0, 1.62, 0)
  found.sort((a, b) => a.y - b.y) // the low ones first: those are the ones he can reach
  for (const pos of found) {
    if (have(sapling) >= need || tried >= LEAVES_TRIED || (steve.errand && steve.errand.stop)) break
    if (pos.offset(0.5, 0.5, 0.5).distanceTo(eyes()) > REACH_LOG) {
      try {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(pos.x, pos.y, pos.z, 3)), 5000)
      } catch (err) { continue }
      if (pos.offset(0.5, 0.5, 0.5).distanceTo(eyes()) > REACH_LOG) continue
    }
    const block = steve.bot.blockAt(pos)
    if (!block || block.name !== leaves.name) continue
    tried++
    try {
      if (steve.bot.heldItem) await steve.bot.unequip('hand') // shears would drop the leaves themselves, not saplings
      await steve.bot.dig(block, true)
    } catch (err) { continue }
  }
  await collectAround(centre, 8)
  console.log(`[body] broke ${tried} ${kind} leaves; has ${have(sapling)} ${sapling}`)
}

// The sapling goes where the trunk stood: one, or four for a 2x2 trunk (dark oak and pale oak
// only grow from four).
async function plantSapling (tree, e) {
  const kind = tree.wood.replace(/_log$/, '')
  const sapling = steve.bot.registry.itemsByName[`${kind}_sapling`]
  const spots = tree.base.filter((p) => steve.bot.blockAt(p)?.boundingBox === 'empty')
  const need = NEEDS_FOUR.has(kind) ? 4 : 1
  if (sapling && spots.length >= need && have(sapling.name) < need) await shakeLeaves(tree, kind, sapling.name, need)
  if (!sapling || spots.length < need || have(sapling.name) < need) { e.unplanted++; return }
  for (const spot of (need === 4 ? spots : spots.slice(0, 1))) {
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(spot.x, spot.y, spot.z, 3)), 10000)
      await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === sapling.name), 'hand')
      await steve.bot.placeBlock(steve.bot.blockAt(spot.offset(0, -1, 0)), new Vec3(0, 1, 0))
    } catch (err) {
      console.log(`[body] couldn't plant a ${sapling.name}: ${err.message}`)
      e.unplanted++
      return
    }
  }
  e.planted++
}

module.exports = { fellTree, nextTree, treeOf }
