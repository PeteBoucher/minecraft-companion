// Building from a template: the brain picks the shape and size, the body works out the blocks
// (following the ground) and places them. Only into empty space, so a build never overwrites
// anything; and every block placed is reported, so the build can be taken down again.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { become, waitOutFight } = require('../activity')
const { holdToolFor } = require('./blocks')
const { describe, finishErrand } = require('./index')
const { collectAround, pickUpDrops } = require('./pickup')
const { WATERY, isFree, placeBlockAt, placeFromAbove } = require('./place')
const { isGround } = require('./protect')
const { emit } = require('../link')
const { bridging, walkWithinReach } = require('../moving')
const { playerEntity } = require('../players')
const { have } = require('../world')
const { workstation } = require('./make')
const { sleep, withTimeout } = require('../util')

const MAX_LENGTH = 32
const MAX_HEIGHT = 4 // he builds from the ground: the top row has to be within reach
const GROUND_STEP = 3 // how far up or down the ground may go from one column to the next
const COMPASS = { north: [0, -1], east: [1, 0], south: [0, 1], west: [-1, 0] }
const MAX_BRIDGE = 32
const NEAR_EDGE = 3 // the bank ahead he skips to find the edge: players don't stand right on it
const LAVA = /^(lava|magma_block)$/
const BRIDGES = new Set(['bridge', 'walled_bridge']) // 1 wide; 3 wide with a wall block along each side

// The way a player is facing, to the nearest of north, east, south and west.
function facing (yaw) {
  const dx = -Math.sin(yaw)
  const dz = -Math.cos(yaw)
  if (Math.abs(dx) > Math.abs(dz)) return dx > 0 ? 'east' : 'west'
  return dz > 0 ? 'south' : 'north'
}

// A wall from just in front of `start`, running `way`, following the ground up and down hills.
// Cells that aren't free (a tree, a house, the hill itself) are left out and counted.
function planWall (start, way, length, height) {
  const [dx, dz] = COMPASS[way]
  const cells = []
  let blocked = 0
  let y = Math.floor(start.y)
  for (let i = 1; i <= length; i++) {
    const x = Math.floor(start.x) + dx * i
    const z = Math.floor(start.z) + dz * i
    let base = y
    // Uphill only over natural ground: a chest or a fence in the way is in the way, not a step.
    for (let up = 0; up < GROUND_STEP && isGround(steve.bot.blockAt(new Vec3(x, base, z))?.name ?? ''); up++) base++
    for (let down = 0; down < GROUND_STEP && isFree(new Vec3(x, base - 1, z)); down++) base-- // downhill
    if (!isFree(new Vec3(x, base, z))) { blocked += height; continue } // a cliff: nothing to build on here
    y = base
    for (let h = 0; h < height; h++) {
      const cell = new Vec3(x, base + h, z)
      if (isFree(cell)) cells.push(cell)
      else blocked++
    }
  }
  return { cells, blocked }
}

// A bridge, 1 wide, straight ahead `way` from where `start` stands, level with the ground there,
// over water, air or a ravine until it reaches ground: land at deck level, or a shore one below.
// The edge may be a few blocks ahead: bank in between is skipped, and a step down before the gap
// is decked over, so the bridge stays level. -> {cells} from the near end out (the order he
// places them), or {error}.
function planBridge (start, way) {
  const [dx, dz] = COMPASS[way]
  const y = Math.floor(start.y) - 1 // the block he stands on: the deck is level with it
  const cells = []
  let gap = false
  for (let i = 1; cells.length < MAX_BRIDGE; i++) {
    const cell = new Vec3(Math.floor(start.x) + dx * i, y, Math.floor(start.z) + dz * i)
    const here = steve.bot.blockAt(cell)
    const below = steve.bot.blockAt(cell.offset(0, -1, 0))
    if (!here || !below) return { error: "it's too far across to see" }
    if (LAVA.test(here.name) || LAVA.test(below.name)) return { error: "there's lava in the way, and bridges over lava are too dangerous" }
    // Roofed over (a hollow under a path, a cave): no room to stand on it, so it's no gap to bridge.
    // (A lily pad on the water is no roof.)
    const open = (pos) => isFree(pos) || steve.bot.blockAt(pos)?.name === 'lily_pad'
    const roofed = !open(cell.offset(0, 1, 0)) || !open(cell.offset(0, 2, 0))
    const solid = !open(cell) || roofed
    const step = !solid && !WATERY.has(here.name) && !open(below.position) && !WATERY.has(below.name) // ground one below
    if (gap && (solid || step)) return { cells } // the other side
    if (!gap) {
      if (i > NEAR_EDGE + 2) break // no edge within a few steps
      if (solid && !cells.length) continue // bank between them and the edge
      if (solid) break // a dip, then ground again: no gap
      cells.push(cell) // a step down (decked over) or the start of the gap
      gap = !step
      continue
    }
    cells.push(cell)
  }
  if (!gap) return { error: 'there\'s no gap just ahead: stand at the edge of the water or the drop, facing across' }
  return { error: `the ground drops away and doesn't come back up to this height within ${MAX_BRIDGE} blocks` }
}

// A walled bridge: 3 wide, slice by slice from the near end, each slice the middle of the deck, its
// left and right, then a wall block on each side. -> [[x, y, z, null, role]...] (role: deck | side |
// wall; the brain fills in the block). Sides already solid (the bank) are left as they are.
function withWalls (centers, way) {
  const [dx, dz] = COMPASS[way]
  const across = new Vec3(Math.abs(dz), 0, Math.abs(dx))
  const out = []
  for (const c of centers) {
    const sides = [c.plus(across), c.minus(across)]
    out.push([c.x, c.y, c.z, null, 'deck'])
    for (const side of sides) if (isFree(side)) out.push([side.x, side.y, side.z, null, 'side'])
    for (const side of sides) {
      const wall = side.offset(0, 1, 0)
      if (isFree(wall)) out.push([wall.x, wall.y, wall.z, null, 'wall'])
    }
  }
  return out
}

// {cmd: "plan_build", shape: "wall" | "bridge" | "walled_bridge", username, length, height, way?} -> the cells, without building anything.
function planBuild (msg) {
  const player = playerEntity(msg.username)
  if (player.error) return { ok: false, message: player.error }
  if (BRIDGES.has(msg.shape)) {
    const way = COMPASS[msg.way] ? msg.way : facing(player.entity.yaw) // "a bridge to the north", or the way they face
    const { cells, error } = planBridge(player.entity.position, way)
    console.log(`[body] ${msg.shape} from ${player.entity.position.floored()} facing ${way}: ` + (error || `${cells.length} long`))
    if (error) return { ok: false, message: error }
    const walled = msg.shape === 'walled_bridge'
    const station = walled ? workstation() : null
    return {
      ok: true,
      message: `a bridge ${cells.length} long, running ${way} from ${player.username}`,
      way,
      length: cells.length,
      height: 1,
      cells: walled ? withWalls(cells, way) : cells.map((c) => [c.x, c.y, c.z]),
      workstation: station ? station.name : null,
      blocked: 0
    }
  }
  if (msg.shape !== 'wall') return { ok: false, message: `Steve can't build a ${msg.shape} yet` }
  const length = Math.max(1, Math.min(Number(msg.length) || 1, MAX_LENGTH))
  const height = Math.max(1, Math.min(Number(msg.height) || 1, MAX_HEIGHT))
  const way = facing(player.entity.yaw)
  const { cells, blocked } = planWall(player.entity.position, way, length, height)
  return {
    ok: true,
    message: `a wall ${length} long and ${height} high, running ${way} from ${player.username}: ${cells.length} blocks` +
      (blocked ? ` (${blocked} places already have something in them, so they're left as they are)` : ''),
    way,
    length,
    height,
    cells: cells.map((c) => [c.x, c.y, c.z]),
    blocked
  }
}

// {cmd: "build", item, cells: [[x, y, z, item?, role?]...], shape?, whole?}: place them, lowest first, otherwise
// in the order given (a bridge: from the near end out, sneaking at the edge). A cell's own item (a wall
// block) is used instead of `item`; role is a walled bridge's deck | side | wall. Answers at once; then
// {type: "build_done", reason, placed: [cells as given], left} (reason: done | out_of_blocks | stuck | fell | stopped | hurt | died | error)
// A bridge carried on sends only the cells left, and `whole`, all of its cells: where he stands for
// each comes from the whole bridge (from the cells left alone he lost the line and placed from the water).
// (Blocks from the storage chest are fetched first with "withdraw": the brain hops him there and back.)
function startBuild (msg) {
  if (steve.errand) return { ok: false, message: `already ${describe(steve.errand)}` }
  const item = String(msg.item || '')
  if (!steve.bot.registry.blocksByName[item]) return { ok: false, message: `${item} isn't a block he can place` }
  const cells = toCells(msg.cells, item)
  if (!cells.some((c) => have(c.item))) return { ok: false, message: `Steve has no ${item.replace(/_/g, ' ')}` }
  const placed = []
  steve.errand = {
    item, items: [item], targets: new Set(), stop: null, doing: `building with ${item.replace(/_/g, ' ')}`,
    report: (reason, extra) => {
      console.log(`[body] build ${reason}: placed ${placed.length} of ${cells.length}`)
      emit({ type: 'build_done', reason, placed: placed.map((c) => c.raw), left: cells.length - placed.length, ...extra })
    }
  }
  become('working')
  console.log(`[body] building: ${cells.length} ${item}`)
  const bridge = BRIDGES.has(msg.shape) && cells.length > 0
  const whole = bridge && Array.isArray(msg.whole) ? toCells(msg.whole, item) : cells
  runBuild(steve.errand, cells, placed, bridge ? whole[0].y : null, whole)
    .catch((err) => finishErrand('error', { error: err.message }))
    .finally(() => { if (bridge) bridging(false); steve.bot.setControlState('sneak', false) })
  return { ok: true, message: `building with ${cells.length} ${item.replace(/_/g, ' ')}` }
}

async function runBuild (e, cells, placed, deckY, whole = cells) {
  if (deckY !== null) return runBridge(e, cells, placed, deckY, whole)
  // Bottom row first, so each block has the one below it (or the one beside it) to go against;
  // otherwise as given (the sort keeps the order of equals: a bridge goes from the near end out).
  let todo = [...cells].sort((a, b) => a.y - b.y)
  while (todo.length) {
    const later = []
    for (const cell of todo) {
      if (e.stop) return finishErrand(e.stop)
      await waitOutFight()
      if (steve.errand !== e) return
      if (!have(cell.item)) return finishErrand('out_of_blocks')
      if (!isFree(cell)) continue // something got there first: leave it
      if (await placeBlockAt(cell, cell.item)) placed.push(cell)
      else if (!steve.fighting) later.push(cell)
    }
    if (later.length === todo.length) return finishErrand(later.length ? 'stuck' : 'done')
    todo = later // try those again: the blocks placed since may give them something to go against
  }
  finishErrand('done')
}

// A bridge goes strictly from the near end out, each block placed from on top of the one before
// (the bank for the first), sneaking. Never out of order: with the ordinary placing, a block he
// couldn't reach was skipped and the next one went against the far side, the wrong end.
async function runBridge (e, cells, placed, deckY, whole = cells) {
  const centers = whole.filter((c) => c.role === 'deck')
  // To the bank first, the ordinary way: he may be up a slope from it, further down than the
  // bridge's moves allow (he stood two blocks above it and never got there).
  const bank = centers.length && behind(centers[0], centers)
  if (bank) {
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(bank.x, bank.y + 1, bank.z)), 30000)
    } catch (err) {
      if (!e.stop) console.log(`[body] couldn't get to the start of the bridge at ${bank}: ${err.message}`)
    }
  }
  bridging(true) // on the bridge: no drops and no swimming, only steps he can step back up
  try {
    for (const cell of cells) {
      let ok = false
      for (let attempt = 0; attempt < 2 && !ok; attempt++) {
        if (e.stop) return finishErrand(e.stop)
        await waitOutFight()
        if (steve.errand !== e) return
        if (!have(cell.item)) return finishErrand('out_of_blocks')
        if (!isFree(cell)) { ok = true; break } // something got there first: go on from it
        steve.bot.setControlState('sneak', true) // at the edge: he can't step off
        const { stand, ref } = footing(cell, centers)
        ok = stand ? await placeFromAbove(ref, cell, cell.item, stand) : await placeBlockAt(cell, cell.item)
        if (offTheEdge(centers, deckY)) {
          console.log(`[body] fell off the bridge at ${steve.bot.entity.position.floored()} (deck at y ${deckY})`)
          return finishErrand('fell')
        }
        if (ok) placed.push(cell)
      }
      if (!ok) return finishErrand('stuck') // the rest needs this one to stand on
    }
    finishErrand('done')
  } finally {
    bridging(false)
  }
}

// The cells of a build as Vec3s, each with its block (`item` unless it has its own) and role.
function toCells (list, item) {
  return (list || []).map((raw) => {
    const cell = new Vec3(raw[0], raw[1], raw[2])
    cell.item = raw[3] || item
    cell.role = raw[4] || 'deck'
    cell.raw = raw
    return cell
  })
}

// Where he stands for a bridge cell, and the block it goes against (or comes off): a deck block from
// the one behind it; a side from the middle of its slice; a wall on top of its side, from the middle.
// {} when there's nothing there to stand on.
function footing (cell, centers) {
  if (cell.role === 'deck') {
    const ref = behind(cell, centers)
    return ref ? { stand: ref, ref } : {}
  }
  const side = cell.role === 'wall' ? cell.offset(0, -1, 0) : cell
  const middle = centerOf(side, centers)
  if (!middle || isFree(middle)) return {}
  if (cell.role === 'wall') return isFree(side) ? {} : { stand: middle, ref: side }
  return { stand: middle, ref: middle }
}

// The middle of the slice a side block is in.
function centerOf (side, centers) {
  const [dx, dz] = lineOf(centers)
  return centers.find((c) => c.y === side.y && Math.abs(c.x - side.x) + Math.abs(c.z - side.z) === 1 &&
    (side.x - c.x) * dx + (side.z - c.z) * dz === 0) || null
}

// The way a bridge runs, from its first block to its last ([0, 0] for a single block).
function lineOf (centers) {
  if (centers.length < 2) return [0, 0]
  const last = centers[centers.length - 1]
  return [Math.sign(last.x - centers[0].x), Math.sign(last.z - centers[0].z)]
}

// The block a bridge cell goes against: the one just behind it, towards the bank (the bank itself
// for the first), if it's there to stand on. null for a 1-block bridge (no way to tell which way).
function behind (cell, cells) {
  if (cells.length < 2) return null
  const [dx, dz] = lineOf(cells)
  const ref = cell.offset(-dx, 0, -dz)
  return isFree(ref) ? null : ref
}

// Off the bridge: below the deck and in the water, or over the gap in the bridge's line. Just
// standing a block lower on the bank isn't (once that stopped a bridge before its first block).
function offTheEdge (cells, deckY) {
  const p = steve.bot.entity.position
  if (p.y >= deckY + 0.5) return false
  if (steve.bot.entity.isInWater) return true
  const x = Math.floor(p.x)
  const z = Math.floor(p.z)
  return cells.some((c) => c.x === x && c.z === z)
}

// {cmd: "unbuild", item, cells, shape?}: take down what he built, in the reverse of the order given
// (the order he placed them: a wall top first, a bridge from the far end back), and pick the blocks up.
// A bridge he takes down from on it: standing on the block behind each one, sneaking, never in the
// water. What falls in he gathers from the bank at the end, where he can.
// Only blocks that are still his material; anything changed since is left alone. (The brain puts
// the ones that came from the storage chest back with "deposit".)
// -> {type: "build_done", undo: true, reason, removed: [cells as given], left, picked (of all its blocks),
//    picked_by: {item: n} (walls apart from the deck's blocks)}
function startUnbuild (msg) {
  if (steve.errand) return { ok: false, message: `already ${describe(steve.errand)}` }
  const item = String(msg.item || '')
  const placedOrder = toCells(msg.cells, item)
  const cells = [...placedOrder].reverse()
  const items = [...new Set(cells.map((c) => c.item))]
  const sample = cells.map((c) => steve.bot.blockAt(c)).find((b) => b && b.name === item)
  if (sample && !canHarvest(sample)) {
    return { ok: false, reason: 'need_tool', message: `he needs ${toolFor(sample)} to take down ${item.replace(/_/g, ' ')}: by hand the blocks break into nothing` }
  }
  const removed = []
  const before = count(items)
  const beforeBy = Object.fromEntries(items.map((n) => [n, count([n])]))
  steve.errand = {
    item, items, targets: new Set(items), stop: null, doing: 'taking down a build',
    report: (reason, extra) => {
      const picked = Math.max(0, count(items) - before)
      const pickedBy = Object.fromEntries(items.map((n) => [n, Math.max(0, count([n]) - beforeBy[n])]))
      console.log(`[body] took down ${removed.length} of ${cells.length}, picked up ${picked}: ${reason}`)
      emit({ type: 'build_done', undo: true, reason, removed: removed.map((c) => c.raw), left: cells.length - removed.length, picked, picked_by: pickedBy, ...extra })
    }
  }
  become('working')
  const centers = placedOrder.filter((c) => c.role === 'deck')
  const bridge = BRIDGES.has(msg.shape) && centers.length > 1
  runUnbuild(steve.errand, cells, removed, bridge ? centers : null)
    .catch((err) => finishErrand('error', { error: err.message }))
    .finally(() => { if (bridge) bridging(false); steve.bot.setControlState('sneak', false) })
  return { ok: true, message: `taking down ${cells.length} ${item.replace(/_/g, ' ')}` }
}

async function runUnbuild (e, cells, removed, bridge) {
  const bank = bridge && behind(bridge[0], bridge)
  if (bank) { // to the bank the ordinary way (he may be up a slope from it), then onto the bridge
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(bank.x, bank.y + 1, bank.z)), 30000)
    } catch (err) {
      if (!e.stop) console.log(`[body] couldn't get to the end of the bridge at ${bank}: ${err.message}`)
    }
  }
  if (bridge) bridging(true)
  for (const cell of cells) {
    if (e.stop) return finishErrand(e.stop)
    await waitOutFight()
    if (steve.errand !== e) return
    const block = steve.bot.blockAt(cell)
    if (!block || block.name !== cell.item) continue
    if (!canHarvest(block)) return finishErrand('need_tool', { block: block.name }) // his pickaxe broke
    try {
      const { stand } = bridge ? footing(cell, bridge) : {}
      if (stand) { // on the bridge: behind it, or in the middle of its slice, sneaking at the edge
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(stand.x, stand.y + 1, stand.z)), 20000)
        steve.bot.setControlState('sneak', true)
      } else {
        await walkWithinReach(cell)
      }
      await holdToolFor(steve.bot.blockAt(cell))
      await steve.bot.dig(steve.bot.blockAt(cell), true)
      removed.push(cell)
      if (bridge) await pickUpDropsAbove(bridge)
      else await pickUpDrops(cell)
    } catch (err) {
      if (!e.stop) console.log(`[body] couldn't take down ${cell.item} at ${cell}: ${err.message}`)
    }
  }
  if (bridge) { // back on the bank: now he may go after what fell in, as anywhere else
    bridging(false)
    steve.bot.setControlState('sneak', false)
  }
  await collectAround(steve.bot.entity.position, 8) // anything that rolled away
  finishErrand('done')
}

// On a bridge, only the drops lying on its middle: going after the rest would take him off it. (A wall
// block drops onto its side block, right next to him: those come to him by themselves.)
async function pickUpDropsAbove (centers) {
  await sleep(600)
  const deckY = centers[0].y
  const drops = Object.values(steve.bot.entities).filter((en) => en.name === 'item' && en.position.y >= deckY + 0.9 &&
    en.position.distanceTo(steve.bot.entity.position) < 4 &&
    centers.some((c) => c.x === Math.floor(en.position.x) && c.z === Math.floor(en.position.z)))
  for (const drop of drops) {
    if (!steve.bot.entities[drop.id]) continue
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(Math.floor(drop.position.x), deckY + 1, Math.floor(drop.position.z))), 5000)
    } catch (err) { /* not on the deck: leave it */ }
  }
}

function count (items) {
  return steve.bot.inventory.items().filter((i) => items.includes(i.name)).reduce((n, i) => n + i.count, 0)
}

// Breaking it gives the block back (cobblestone needs a pickaxe, or it's lost).
function canHarvest (block) {
  const tool = steve.bot.pathfinder.bestHarvestTool(block)
  return block.canHarvest(tool ? tool.type : null)
}

// The simplest tool that harvests this block: "a wooden pickaxe".
function toolFor (block) {
  const names = Object.keys(block.harvestTools || {}).map((id) => steve.bot.registry.items[id]?.name).filter(Boolean)
  const name = names.find((n) => n.startsWith('wooden_')) || names[0] || 'the right tool'
  return `a ${name.replace(/_/g, ' ')}`
}

module.exports = { behind, facing, footing, offTheEdge, planBridge, planBuild, planWall, startBuild, startUnbuild, toCells, withWalls }
