// Trees: every log, top down, then a sapling. Trees too tall to reach from the ground (giant jungle
// and spruce, about 30 high) from a tower: a pillar beside the trunk, cut top down on the way down.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { waitOutFight } = require('../activity')
const { ERRAND_RADIUS, holdToolFor } = require('./blocks')
const { climbBlock, jumpAndPlace, pillarDown } = require('./climb')
const { collectAround } = require('./pickup')
const { mayBreak } = require('./protect')
const { RETREAT_HP } = require('../survival')
const { bridging } = require('../moving')
const { withTimeout } = require('../util')
const { blockIds, have, inTree, roomFor } = require('../world')

// Our rule: never leave a floating tree top. So Steve only takes on a tree he can finish, from the
// ground or from a tower beside it, chops it from the top down (if he has to stop, what's left is a
// shorter tree, never a floating top) and then plants a sapling where it stood.
const REACH_LOG = 4.3 // a player reaches 4.5 blocks from the eyes; a little margin
const TREE_MAX_LOGS = 80
const TREE_SPREAD = 8 // blocks from the first log: big oak branches, acacia arms
const SOIL = new Set(['dirt', 'grass_block', 'podzol', 'coarse_dirt', 'rooted_dirt', 'mud', 'moss_block'])
const NEEDS_FOUR = new Set(['dark_oak', 'pale_oak']) // these saplings only grow as a 2x2
const GIANT_FROM_FOUR = new Set(['jungle', 'spruce']) // a 2x2 of these grows a giant (one, a small tree)
const TOWER_MAX = 40 // his feet at most this high above the ground on a tower
const NEAR = [-1, 0, 1].flatMap((dx) => [-1, 0, 1].flatMap((dy) => [-1, 0, 1].map((dz) => [dx, dy, dz])))
  .filter(([dx, dy, dz]) => dx || dy || dz)

// All the logs of the tree this log belongs to (same wood, touching, branches too), or a reason not to.
// A tree turned down still lists the logs found, so the whole of it can be skipped at once.
const TREE_SKIP_MAX = 400 // logs followed to skip a giant in one go
function treeOf (start) {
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
  if (logs.length >= TREE_SKIP_MAX) return no('too big')
  if (!logs.every((p) => mayBreak(steve.bot.blockAt(p)))) return no('too close to something built')
  const inLogs = new Set(logs.map((p) => p.toString()))
  logs.sort((a, b) => b.y - a.y) // top first
  const lowest = logs[logs.length - 1].y
  const base = logs.filter((p) => p.y === lowest && SOIL.has(steve.bot.blockAt(p.offset(0, -1, 0))?.name))
  const stands = new Map()
  for (const log of logs) {
    const spot = logs.length <= TREE_MAX_LOGS && standFor(log, inLogs)
    if (!spot) {
      const tower = towerFor(logs, inLogs)
      return tower ? { wood, logs, base, tower } : no('too tall to reach from the ground or from a tower')
    }
    stands.set(log.toString(), spot)
  }
  return { wood, logs, stands, base }
}

// A tower for a tree too tall to reach from the ground: a spot on the ground by the trunk where a
// pillar can go up, with nothing but air, natural leaves and vines in the way, and from which every
// log can be reached, cutting top down as the pillar comes down a block at a time. The lowest one.
// -> { spot (his feet on the ground), height (blocks of pillar), levels (log -> his feet then) }, or null.
function towerFor (logs, inLogs) {
  const lowest = logs[logs.length - 1].y
  const spots = new Map()
  // Next to the trunk, or a block out: a jungle giant's branches reach 4-5 blocks out (playtest: from
  // right beside the trunk, one branch or another was always out of reach).
  for (const log of logs.filter((p) => p.y === lowest)) {
    for (let dx = -2; dx <= 2; dx++) {
      for (let dz = -2; dz <= 2; dz++) {
        const spot = log.offset(dx, 0, dz)
        if (!inLogs.has(spot.toString())) spots.set(spot.toString(), spot)
      }
    }
  }
  let best = null
  for (const spot of spots.values()) {
    const plan = towerFrom(spot, logs, inLogs)
    if (plan && (!best || plan.height < best.height)) best = plan
  }
  return best
}

const CLIMB_THROUGH = /^(vine|cocoa|glow_lichen)$/ // grows on trunks: dug out of the way
function inTheWay (pos, inLogs) {
  const b = steve.bot.blockAt(pos)
  if (!b) return true // not loaded
  if (inLogs.has(b.position.toString())) return true
  if (b.boundingBox === 'empty' && b.name !== 'water' && b.name !== 'lava') return false
  if (b.name.endsWith('_leaves')) return String(b.getProperties().persistent) !== 'false'
  return !CLIMB_THROUGH.test(b.name)
}

// The ground beside a trunk isn't always level with its foot: on a slope, or over vines and a dip (playtest:
// a jungle giant whose every log was in reach from the low side got no tower).
function groundAt (column, inLogs) {
  for (let y = column.y + 2; y >= column.y - 4; y--) {
    const feet = new Vec3(column.x, y, column.z)
    const under = steve.bot.blockAt(feet.offset(0, -1, 0))
    if (!under || under.boundingBox !== 'block' || under.name.endsWith('_leaves') || /magma|cactus/.test(under.name) ||
      inLogs.has(under.position.toString())) continue
    return inTheWay(feet, inLogs) || inTheWay(feet.offset(0, 1, 0), inLogs) ? null : feet
  }
  return null
}

function towerFrom (column, logs, inLogs) {
  const spot = groundAt(column, inLogs)
  if (!spot) return null
  const reaches = (log, feet) => new Vec3(spot.x + 0.5, feet + 1.62, spot.z + 0.5).distanceTo(log.offset(0.5, 0.5, 0.5)) <= REACH_LOG
  const ranges = []
  for (const log of logs) {
    let lo = null
    let hi = null
    for (let feet = spot.y; feet <= spot.y + TOWER_MAX; feet++) {
      if (!reaches(log, feet)) continue
      if (lo === null) lo = feet
      hi = feet
    }
    if (lo === null) return null
    ranges.push({ lo, hi })
  }
  // Top down: each log from as high as the one before it, or lower if it has to be.
  let feet = Math.max(...ranges.map((r) => r.lo))
  const levels = new Map()
  logs.forEach((log, i) => {
    feet = Math.min(feet, ranges[i].hi)
    levels.set(log.toString(), feet)
  })
  if (logs.some((log, i) => levels.get(log.toString()) < ranges[i].lo)) return null
  const height = levels.get(logs[0].toString()) - spot.y
  for (let y = spot.y; y <= spot.y + height + 1; y++) if (inTheWay(new Vec3(spot.x, y, spot.z), inLogs)) return null
  return { spot, height, levels }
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

// The next tree to fell: the nearest, from the ground or from a tower (if he has the blocks to climb
// on; short of them, e.climbNeed says how many it takes). Bushes (a log or two) only when there's
// nothing better: in a jungle there are hundreds, and he spent a whole errand on them, a log each,
// next to giants (playtest). Trees he can't fell are remembered and skipped whole (every log of
// them), and the search goes on past them: one giant mustn't hide the forest.
const TREE_SEARCH_ROUNDS = 20
const BUSH = 2 // logs
function nextTree (e, skip, canClimb = (height, wood) => Boolean(climbBlock(height, wood))) {
  const ids = blockIds(e.targets)
  const passed = new Set() // trees looked at but not taken, this search only
  e.climbNeed = 0
  let tall = null
  let bush = null
  for (let round = 0; round < TREE_SEARCH_ROUNDS; round++) {
    const candidates = steve.bot.findBlocks({
      matching: ids,
      useExtraInfo: (block) => !skip.has(block.position.toString()) && !passed.has(block.position.toString()) && mayBreak(block),
      maxDistance: ERRAND_RADIUS,
      count: 12
    })
    if (!candidates.length) break
    for (const pos of candidates) { // nearest first
      if (skip.has(pos.toString()) || passed.has(pos.toString())) continue // part of a tree already looked at
      const tree = treeOf(pos)
      if (tree.stands && tree.logs.length > BUSH) return tall && canClimb(tall.tower.height, tall.wood) ? tall : tree
      if (tree.stands || tree.tower) {
        if (tree.stands) bush = bush || tree
        else tall = tall || tree
        for (const log of tree.logs) passed.add(log.toString())
        continue
      }
      console.log(`[body] leaving the tree at ${pos}: ${tree.why} (${tree.logs.length} logs)`)
      skip.add(pos.toString())
      for (const log of tree.logs) skip.add(log.toString())
    }
  }
  if (tall && canClimb(tall.tower.height, tall.wood)) return tall
  if (bush) return bush
  if (!tall) return null
  e.climbNeed = tall.tower.height
  console.log(`[body] a ${tall.wood} tree too tall to reach from the ground: ${tall.tower.height} blocks to climb on`)
  return null
}

async function fellTree (tree, e) {
  if (tree.tower) return fellFromTower(tree, e)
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

// Up a pillar beside the trunk, clearing leaves and vines above his head as he goes, then cut the
// tree top down, coming down a block whenever the next log needs it, digging the pillar away under
// him so nothing of his is left. Whatever stops him, he comes down first.
async function fellFromTower (tree, e) {
  const { spot, height, levels } = tree.tower
  const item = climbBlock(height, tree.wood) // not its own wood: the count would come and go
  if (!item) return false
  const pillar = []
  const feet = () => (pillar.length ? pillar[pillar.length - 1].y + 1 : spot.y)
  const quit = () => e.stop || steve.errand !== e || steve.bot.health <= RETREAT_HP
  console.log(`[body] climbing ${height} ${item} beside the ${tree.wood} at ${spot}`)
  try {
    for (let tries = 0; ; tries++) { // a mob can interrupt the walk there: after the fight, again
      await waitOutFight()
      if (quit()) return false
      try {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(spot.x, spot.y, spot.z)), 30000)
        break
      } catch (err) {
        if (!steve.fighting || tries >= 5) throw err
      }
    }
    steve.bot.pathfinder.setGoal(null)
    bridging(true) // a fight up there mustn't walk him off the top (not before: the walk there failed)
    if (!steve.bot.entity.position.floored().equals(spot)) throw new Error(`he's at ${steve.bot.entity.position.floored()}, not the spot`)
    while (feet() < spot.y + height) {
      if (quit()) return false
      const at = new Vec3(spot.x, feet(), spot.z)
      await clearAbove(at)
      if (!await jumpAndPlace(item, pillar)) throw new Error(`his ${item} didn't go in`)
      if (!pillar[pillar.length - 1].equals(at)) throw new Error(`his pillar went up at ${pillar[pillar.length - 1]}, not ${at}`)
    }
    for (const log of tree.logs) {
      if (quit() || !roomFor(tree.wood)) return false
      while (feet() > levels.get(log.toString())) await pillarDown([pillar.pop()])
      const block = steve.bot.blockAt(log)
      if (!block || block.name !== tree.wood) continue
      await holdToolFor(block)
      await steve.bot.dig(block, true)
      e.dug.add(log.toString())
    }
  } catch (err) {
    if (!e.stop) console.log(`[body] couldn't finish the ${tree.wood} from a tower at ${spot}: ${err.message}`)
    return false
  } finally {
    try { await pillarDown(pillar) } catch (err) { console.log(`[body] couldn't take his pillar down: ${err.message}`) }
    bridging(false)
  }
  await collectAround(tree.base[0] || spot, 10)
  e.trees++
  await plantSapling(tree, e)
  // Logs that landed in the leaves come down as the leaves decay, after the first sweep (probe: 8 of
  // 101 jungle logs were lying round the trunk by the time he'd planted).
  await collectAround(tree.base[0] || spot, 10)
  return true
}

// Leaves (natural ones) and vines in his head's way for the next jump up the pillar.
async function clearAbove (feet) {
  for (const up of [1, 2]) {
    const b = steve.bot.blockAt(feet.offset(0, up, 0))
    if (!b || (b.boundingBox === 'empty' && !CLIMB_THROUGH.test(b.name))) continue
    if (!b.name.endsWith('_leaves') && !CLIMB_THROUGH.test(b.name)) throw new Error(`${b.name} above his head`)
    if (b.name.endsWith('_leaves') && steve.bot.heldItem) await steve.bot.unequip('hand') // saplings, not leaves
    await steve.bot.dig(b, true)
  }
}

// Leaves drop saplings as they decay, but that takes minutes. So Steve breaks the tree's leaves he
// can reach from the ground until he has enough saplings: natural ones that no log holds up any more
// (distance 7), which would decay anyway. Not a neighbour's: in a jungle he stripped the trees around
// the ones he felled, and their branches were left bare, looking like floating logs (playtest).
const LEAVES_TRIED = 30
async function shakeLeaves (tree, kind, sapling, need) {
  const leaves = steve.bot.registry.blocksByName[`${kind}_leaves`]
  if (!leaves) return
  const centre = tree.base[0] || tree.logs[tree.logs.length - 1]
  const found = steve.bot.findBlocks({
    point: centre,
    matching: leaves.id,
    useExtraInfo: (b) => String(b.getProperties().persistent) === 'false' && Number(b.getProperties().distance ?? 7) >= 7 &&
      mayBreak(b),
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
  const giant = tree.tower && GIANT_FROM_FOUR.has(kind) && tree.base.length >= 4 // replanted as a giant or not at all
  const need = NEEDS_FOUR.has(kind) || giant ? 4 : 1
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

module.exports = { fellTree, nextTree, towerFor, treeOf }
