// Mining (milestone 9): Steve digs his own way down to ore, the way players do. A staircase, 1 wide
// and 3 high, a step down each block, from where he was asked to the level the ore is best at; then a
// tunnel along that level, 1 wide and 2 high, until he has what he was asked for. Torches on the left
// going in (torches.js lights the way as on a cave errand), ore showing in the walls, roof or floor
// taken as he passes, and back out the way he came. Water, lava or a cave opening beside the way he
// digs gets sealed with a block of the stone he carries first, as players do; a gap in the floor is
// filled. The mine stays: players can use it.

const fs = require('fs')
const path = require('path')
const { goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')
const steve = require('../steve')
const { become, waitOutFight } = require('../activity')
const { holdToolFor } = require('./blocks')
const { describe, finishErrand, handsFree } = require('./index')
const { SPAWN_PROTECTION, inSpawnArea, mayBreak, nearBuilt, protectZones } = require('./protect')
const { inTheDark } = require('./torches')
const { emit } = require('../link')
const { RETREAT_HP } = require('../survival')
const { sleep, withTimeout } = require('../util')
const { have, openToSky } = require('../world')
const { markChest, markDug, markSealed, markTorch, marks } = require('../marks')

const COMPASS = { north: [0, -1], east: [1, 0], south: [0, 1], west: [-1, 0] }
const LIQUID = /^(water|lava|bubble_column|seagrass|tall_seagrass|kelp|kelp_plant)$/
// Blocks that fall: one of the names in the brackets exactly (the ")" closes that list), or any name
// ending in concrete_powder (every colour of it).
const FALLS = /^(gravel|sand|red_sand|suspicious_gravel|suspicious_sand)$|concrete_powder$/
const NEAR = 6 // how far he looks for bare ground to start from
const ROOM = 6 // empty slots he needs to set off: a stack of stone every 20 steps or so
const MAX_STEPS = 160 // from the highest ground to the deepest ore, and some
const REUSE_RANGE = 128 // how far away his own mine can be for him to go back to it
const AT_ENTRANCE = 3 // asked for a new mine "here", one of his own this close is the one
const TUNNEL = 32 // how much further the corridor along the bottom goes each time
const MAX_CORRIDOR = 2048 // a sanity check on a saved mine, not a limit he digs to
// Branch mining (step 3): side tunnels off the corridor, BRANCH long, every 3 blocks along it. At every
// 6th block both sides stay on the corridor's level; halfway between, one side climbs 3 steps to the
// level above and the other drops 3 to the level below, swapping sides each time. End-on that's the
// wiki's offset 5-space layout: 5 blocks of rock between branches on a level, levels shifted by 3.
const BRANCH = 16
const BEDROCK = -60 // from here down the bedrock is patchy: no branch goes down into it
const BRANCHES = 8 // side tunnels in one visit
const LEFT = { north: 'west', west: 'south', south: 'east', east: 'north' }
const RIGHT = { north: 'east', east: 'south', south: 'west', west: 'north' }
// Why a branch ended that ends the errand too (anything else, water or a cave, just ends the branch).
// What stops his mine going any further that way: on the stairs, the mine is done with (the next one
// is a new mine); along the corridor, it's done once the side tunnels along it are dug.
const DEAD_END = new Set(['cave', 'water', 'lava', 'drop', 'built', 'blocked', 'spawn', 'refused'])
// Not 'refused' (ground the server won't let him break): that ended the errand and marked the whole
// corridor a dead end, and every visit after tried the same branch again.
// 'treasure': diamond or emerald ore his pickaxe can't take. Left whole for a player, and the errand
// ends so they're told (the mine isn't done with: he stops there again until it's gone).
const ENDS_ERRAND = new Set(['hurt', 'dark', 'need_tool', 'gone', 'done', 'lost_branch', 'treasure'])
// What he seals openings with: the stone and earth he digs. Not sand or gravel (they'd fall).
const SEALS = ['cobblestone', 'cobbled_deepslate', 'stone', 'deepslate', 'andesite', 'diorite', 'granite', 'tuff', 'dirt', 'netherrack']
const PICKAXES = ['wooden_pickaxe', 'stone_pickaxe', 'copper_pickaxe', 'golden_pickaxe', 'iron_pickaxe', 'diamond_pickaxe', 'netherite_pickaxe']
const VEIN = 16 // ore blocks he follows a vein for, from one step
const REACH = 4.5 // how far from his eyes he can dig
const AROUND = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]
// What ore drops: found in his mine, these are counted and handed over, whatever he was sent for.
const ORE_DROPS = ['coal', 'raw_copper', 'raw_iron', 'raw_gold', 'redstone', 'lapis_lazuli', 'diamond', 'emerald']
// Natural underground blocks that aren't on protect.js's list of what an errand may break (that list
// is for the surface): any ore (he takes whatever ore shows in his own tunnel) and the stone of caves.
const UNDERGROUND = /_ore$|^(dripstone_block|smooth_basalt|basalt|clay|mud|packed_mud|moss_block|glow_lichen|amethyst_block|budding_amethyst)$/
// The stone and earth he digs, stored in his mine room's chests when his pockets fill (decision 4).
const STORE = ['cobblestone', 'cobbled_deepslate', 'stone', 'deepslate', 'andesite', 'diorite', 'granite', 'tuff', 'calcite',
  'dirt', 'coarse_dirt', 'rooted_dirt', 'gravel', 'flint', 'sand', 'red_sand', 'sandstone', 'dripstone_block', 'pointed_dripstone',
  'smooth_basalt', 'basalt', 'clay_ball', 'mud', 'netherrack', 'moss_block', 'glow_lichen', 'leaf_litter']
const KEEP = 32 // of the stone he seals with: kept back, not stored
const UNLOAD_AT = 2 // empty slots left when he goes to empty his pockets
const MINES_FILE = path.join(__dirname, '..', '..', 'data', 'mines.json')

// The cells to dig for the next step `way` from `feet`, top first: down the stairs, three (above head
// height, head height and the new feet, one lower); along the tunnel, two (head and feet). And the
// floor he'll stand on.
function nextStep (feet, way, down = true) {
  const [dx, dz] = COMPASS[way]
  const ahead = feet.offset(dx, 0, dz)
  if (!down) return { cells: [ahead.offset(0, 1, 0), ahead], floor: ahead.offset(0, -1, 0), feet: ahead }
  return { cells: [ahead.offset(0, 1, 0), ahead, ahead.offset(0, -1, 0)], floor: ahead.offset(0, -2, 0), feet: ahead.offset(0, -1, 0) }
}

// A step up (into a branch that climbs to the level above): the cell over his head (room to jump),
// and the head and feet cells of the next step, one higher. He stands on what's ahead now.
function upStep (feet, way) {
  const [dx, dz] = COMPASS[way]
  const ahead = feet.offset(dx, 0, dz)
  return { cells: [feet.offset(0, 2, 0), ahead.offset(0, 2, 0), ahead.offset(0, 1, 0)], floor: ahead, feet: ahead.offset(0, 1, 0), up: true }
}

// The branches off the corridor `t` blocks along it: [{side: 'L'|'R', level: 0|3|-3}].
function branchSites (t) {
  if (t <= 0) return []
  if (t % 6 === 0) return [{ side: 'L', level: 0 }, { side: 'R', level: 0 }]
  if (t % 6 !== 3) return []
  return ((t - 3) / 6) % 2 === 0 ? [{ side: 'L', level: 3 }, { side: 'R', level: -3 }] : [{ side: 'L', level: -3 }, { side: 'R', level: 3 }]
}

// The i-th step of a branch to `level`: the first 3 climb or drop to it, the rest are level.
function branchStep (feet, way, i, level) {
  if (i < 3 && level > 0) return upStep(feet, way)
  return nextStep(feet, way, i < 3 && level < 0)
}

const wetness = (b) => /lava/.test(b.name) ? 'lava' : 'water'

// Why he can't dig this step at all (null: he can): one of its own cells is water, lava or a cave
// (he'd be digging into it, not beside it), or the world there isn't loaded.
function unsafe (step, ours = () => false, blockAt = (p) => steve.bot.blockAt(p), sky = openToSky) {
  for (const cell of step.cells) {
    const b = blockAt(cell)
    if (!b) return 'unloaded'
    if (LIQUID.test(b.name)) return wetness(b)
    if (b.boundingBox === 'empty' && !ours(cell) && !sky(cell) && !/torch$/.test(b.name)) return 'cave'
  }
  if (step.floor && !blockAt(step.floor)) return 'unloaded'
  return null
}

// What digging this step would open up, each to be sealed first: water or lava beside one of its cells
// (it would pour into his mine), a cave opening (most caves are plain air; not his own mine, a torch,
// or open sky near the top), and a floor that isn't there or is wet. Each with the cell it's sealed
// against (`from`: still solid until he digs it, so he places onto its far face; the server only checks
// reach) and `fixed: false` for what a block can't go into (a waterlogged block).
function openings (step, ours = () => false, blockAt = (p) => steve.bot.blockAt(p), sky = openToSky) {
  const inStep = new Set(step.cells.map(String))
  const holes = []
  const seen = new Set()
  const add = (at, from, why, fixed = true) => {
    if (seen.has(String(at))) return
    seen.add(String(at))
    holes.push({ at, from, why, fixed })
  }
  for (const cell of step.cells) {
    for (const [x, y, z] of AROUND) {
      const next = cell.offset(x, y, z)
      if (inStep.has(String(next))) continue
      const n = blockAt(next)
      if (!n) continue
      const isFloor = Boolean(step.floor) && next.equals(step.floor)
      if (LIQUID.test(n.name)) add(next, cell, wetness(n))
      else if (String(n.getProperties?.().waterlogged) === 'true') add(next, cell, 'water', false)
      else if (isFloor && n.boundingBox === 'empty') add(next, cell, n.name === 'cave_air' ? 'cave' : 'drop')
      else if (n.boundingBox === 'empty' && !/torch$/.test(n.name) && !ours(next) && !sky(next)) add(next, cell, 'cave')
    }
  }
  return holes
}

// His mines, kept between restarts (data/mines.json): where each starts, which way, the level it's for
// and how far it goes.
function loadMines () {
  try { return JSON.parse(fs.readFileSync(MINES_FILE, 'utf8')) } catch (err) { return [] }
}

// The way down one of his mines: the feet positions, stairs a step down each block to the bottom's
// level, then the tunnel along it to the bottom. Null if the record doesn't add up.
function minePath (mine) {
  if (!COMPASS[mine.way] || !Array.isArray(mine.start) || !Array.isArray(mine.bottom)) return null
  const [dx, dz] = COMPASS[mine.way]
  const bottom = new Vec3(...mine.bottom)
  const start = new Vec3(...mine.start)
  const stairs = start.y - bottom.y
  const foot = start.offset(dx * stairs, -stairs, dz * stairs)
  const tunnel = (bottom.x - foot.x) * dx + (bottom.z - foot.z) * dz
  // Any length (a cap once lost a mine dug further over several visits), but it has to add up.
  if (stairs < 0 || stairs > MAX_STEPS || tunnel < 0 || tunnel > MAX_CORRIDOR || !foot.offset(dx * tunnel, 0, dz * tunnel).equals(bottom)) return null
  const cells = []
  for (let i = 1; i <= stairs; i++) cells.push(start.offset(dx * i, -i, dz * i))
  for (let i = 1; i <= tunnel; i++) cells.push(foot.offset(dx * i, 0, dz * i))
  return cells.length ? cells : null
}

// Where his corridor starts: the foot of the stairs, a step down each block from the entrance to y.
// Always worked out the same way (the first visit once counted from the block after it, and later
// visits put every branch, torch and room a block out from where the first had them).
function corridorStart (start, way, y) {
  const [dx, dz] = COMPASS[way]
  const n = start.y - y
  return start.offset(dx * n, -n, dz * n)
}

// The further of two places down his mine (`a` may be missing): how far along the way it goes.
function further (start, way, a, b) {
  if (!a) return b
  if (!b) return a
  const [dx, dz] = COMPASS[way]
  const far = (p) => (p.x - start.x) * dx + (p.z - start.z) * dz
  return far(b) > far(a) ? b : a
}

// His own mine for this level to go back to (decision 1): the nearest within REUSE_RANGE, or, asked
// for one "here", only one whose entrance is right here.
function mineFor (msg, y, here, mines = loadMines()) {
  const range = msg.here ? AT_ENTRANCE : REUSE_RANGE
  const flat = (m) => Math.hypot(m.start[0] - here.x, m.start[2] - here.z)
  return mines
    .filter((m) => !m.ended && (m.y === undefined ? m.item === msg.item : m.y === y) && minePath(m) && flat(m) <= range)
    .sort((a, b) => flat(a) - flat(b))[0] ?? null
}

// {cmd: "mine", item, items, y, here?, way?, username?, protect}: back to his own mine for that level
// if there's one near (see mineFor), else a new one from where he is; down to y, along it, and back up.
// A new one goes `way`, else the way that player faces, else his own.
function startMine (msg) {
  if (steve.errand) return { ok: false, reason: 'busy', message: `already ${describe(steve.errand)}` }
  const facing = COMPASS[msg.way] ? msg.way : facingWay(steve.bot.players[msg.username]?.entity ?? steve.bot.entity)
  const items = (msg.items || [msg.item]).filter((n) => steve.bot.registry.itemsByName[n])
  const y = Math.floor(Number(msg.y))
  if (!items.length || !Number.isFinite(y)) return { ok: false, message: `can't mine for ${msg.item}` }
  protectZones(msg.protect)
  const here = steve.bot.entity.position.floored()
  const old = mineFor(msg, y, here)
  // Stone he can leave in his mine room (on the way down, or in the one he digs once they're full).
  const canStore = storable().length && (validRoom(old?.room) || have('chest'))
  if (steve.bot.inventory.emptySlotCount() < ROOM && !canStore) {
    const most = Object.entries(steve.bot.inventory.items().reduce((n, i) => ({ ...n, [i.name]: (n[i.name] || 0) + 1 }), {}))
      .sort((a, b) => b[1] - a[1]).slice(0, 3).map(([name]) => name.replace(/_/g, ' '))
    return { ok: false, reason: 'full', message: `his pockets are nearly full (mostly ${most.join(', ')}): he needs room for the stone he digs. Give him a chest to keep and he'll build a store room in his mine for it, or ask him for some of those things back` }
  }
  if (old) return goMining(msg, items, y, new Vec3(...old.start), old.way, minePath(old), old)
  // Can't start one here: back to his own after all (asked in a shelter, he refused and didn't go back to it)
  const instead = () => msg.here ? mineFor({ ...msg, here: false }, y, here) : null
  const no = (refusal) => {
    const mine = instead()
    return mine ? goMining(msg, items, y, new Vec3(...mine.start), mine.way, minePath(mine), mine) : refusal
  }
  if (nearBuilt(here) || nearBuilt(here.offset(0, -1, 0))) {
    return no({ ok: false, reason: 'built', message: "too close to something built: he doesn't dig a mine inside a build" })
  }
  if (inSpawnArea(here)) {
    const s = steve.bot.spawnPoint
    return no({ ok: false, reason: 'spawn', message: `this is the spawn area: the server only lets ops break blocks within ${SPAWN_PROTECTION} of the world spawn (${s.x}, ${s.z}), so he has to start a mine further away than that` })
  }
  const start = groundNear(here)
  if (!start) {
    const on = steve.bot.blockAt(here.offset(0, -1, 0))?.name.replace(/_/g, ' ') ?? 'nothing'
    return no({ ok: false, reason: 'ground', message: `he's on ${on} and there's no bare ground near to start a mine from` })
  }
  if (start.y <= y) return { ok: false, reason: 'deep', message: `he's already at or below y ${y}` }
  return goMining(msg, items, y, start, clearWay(start, facing, undefined, start.y - y + TUNNEL), [])
}

// Sets off: `walked`, the way down his own mine he's going back to (empty for a new one), and its
// record (`mine`: its room and the branches dug) if it's an old one.
function goMining (msg, items, y, start, way, walked, mine = null) {
  const targets = new Set(steve.bot.registry.blocksArray.filter((b) => UNDERGROUND.test(b.name)).map((b) => b.name))
  steve.errand = {
    item: msg.item,
    items,
    targets,
    want: Math.max(1, Number(msg.count) || 16),
    how: 'mine',
    y,
    way,
    start,
    stop: null,
    dug: new Set(),
    doing: `digging a mine for ${msg.item.replace(/_/g, ' ')}`,
    steps: 0,
    path: [start],
    walked, // down his old mine first
    before: count(items),
    found: Object.fromEntries(ORE_DROPS.map((n) => [n, count([n])])), // what he had: the difference is found
    tunnel: walked.filter((p, i) => p.y === (i ? walked[i - 1] : start).y).length, // level moves: the tunnel so far
    sealed: 0,
    room: validRoom(mine?.room),
    deadEnd: mine?.deadEnd ?? null, // why the corridor can't go further
    stored: {}, // what he put in the room's chests, by name
    branches: new Set(Array.isArray(mine?.branches) ? mine.branches : []), // "<t><L|R>": dug
    branchCount: 0, // this visit
    corridor: corridorStart(start, way, y), // where the corridor starts: the foot of the stairs
    deepest: Array.isArray(mine?.bottom) ? new Vec3(...mine.bottom) : null // as far as it went before
  }
  steve.errand.tunnelTo = steve.errand.tunnel + TUNNEL // each visit takes the tunnel TUNNEL further
  const e = steve.errand
  e.report = (reason, extra) => report(e, reason, extra)
  become('working')
  console.log(`[body] mine: ${walked.length ? `back to his mine at ${start}, ${walked.length} blocks down` : 'stairs'} ${way} from ${start} down to y ${y} for ${msg.item}`)
  runMine(e).catch((err) => finishErrand('error', { error: err.message }))
  return { ok: true, old: walked.length > 0, message: walked.length ? `off back to his mine at ${start.x}, ${start.z}` : `off to dig a mine ${way} down to y ${y}` }
}

function count (items) {
  return steve.bot.inventory.items().filter((i) => items.includes(i.name)).reduce((n, i) => n + i.count, 0)
}

// Where to start: where he stands if that's on the ground, else the nearest spot on natural ground
// a few blocks away (asked in a forest, he stood on spruce leaves and wouldn't start at all).
function groundNear (at, blockAt = (p) => steve.bot.blockAt(p), built = nearBuilt) {
  const ok = (p) => {
    const ground = blockAt(p.offset(0, -1, 0))
    if (!ground || ground.boundingBox !== 'block' || /leaves|_log$|_planks$/.test(ground.name)) return false
    for (const c of [p, p.offset(0, 1, 0)]) {
      const b = blockAt(c)
      if (!b || b.boundingBox !== 'empty' || LIQUID.test(b.name)) return false
    }
    return !built(p) && !built(p.offset(0, -1, 0))
  }
  const spots = []
  for (let dx = -NEAR; dx <= NEAR; dx++) {
    for (let dz = -NEAR; dz <= NEAR; dz++) {
      for (let dy = -8; dy <= 2; dy++) spots.push(at.offset(dx, dy, dz))
    }
  }
  return spots.sort((a, b) => a.distanceTo(at) - b.distanceTo(at)).find(ok) ?? null
}

// Which way to dig: the way asked for, unless a tree or anything not natural is in the first few steps
// that way (a trunk at the top of the stairs stopped him at the first step); then the next clear way.
// And not a way that runs into the spawn area within `reach` blocks, where he couldn't dig.
function clearWay (start, facing, blockAt = (p) => steve.bot.blockAt(p), reach = 0, spawnArea = inSpawnArea) {
  const ways = [facing, ...Object.keys(COMPASS).filter((w) => w !== facing)]
  const clear = (way) => {
    const [dx, dz] = COMPASS[way]
    for (let i = 1; i <= reach; i++) if (spawnArea(start.offset(dx * i, 0, dz * i))) return false
    let feet = start
    for (let i = 0; i < 4; i++) {
      const step = nextStep(feet, way)
      for (const cell of step.cells) {
        const b = blockAt(cell)
        if (b && b.boundingBox !== 'empty' && !mayBreak(b)) return false
      }
      feet = step.feet
    }
    return true
  }
  return ways.find(clear) ?? facing
}

// The way someone faces (the player asking, if he can see them), to the nearest of the four.
function facingWay (entity) {
  const yaw = entity.yaw
  const dx = -Math.sin(yaw)
  const dz = -Math.cos(yaw)
  if (Math.abs(dx) > Math.abs(dz)) return dx > 0 ? 'east' : 'west'
  return dz > 0 ? 'south' : 'north'
}

async function runMine (e) {
  let feet = e.start
  let why = 'done'
  if (!steve.bot.entity.position.floored().equals(e.start)) { // off the leaves onto the ground, or to his mine
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(e.start.x, e.start.y, e.start.z)), e.walked.length ? 90000 : 20000)
      if (!steve.bot.entity.position.floored().equals(e.start)) throw new Error(`still at ${steve.bot.entity.position.floored()}`)
    } catch (err) {
      console.log(`[body] mine: couldn't get to ${e.start}: ${err.message}`)
      return finishErrand(e.walked.length ? 'far' : 'stuck', { depth: e.start.y, steps: 0, start: [e.start.x, e.start.y, e.start.z] })
    }
  }
  await markEntrance(e)
  const ours = (p) => own(e, p) || p.equals(e.start) || p.equals(e.start.offset(0, 1, 0)) || inRoom(e, p)
  for (let i = 0; i < e.walked.length; i++) { // down his old mine to where it ends
    const p = e.walked[i]
    await waitOutFight()
    if (steve.errand !== e) return keep(e)
    const down = p.y < feet.y
    for (let d = 0; d <= (down ? 2 : 1); d++) e.dug.add(String(p.offset(0, d, 0)))
    if (!await withHands(() => stepTo(p, false)) && !await walkTo(p)) {
      // A fight (a zombie on his stairs) can leave him further down: carry on from there.
      const at = steve.bot.entity.position.floored()
      const ahead = e.walked.findIndex((q, j) => j > i && q.equals(at))
      if (ahead > 0) {
        console.log(`[body] mine: he's further down his mine, at ${at}: on from there`)
        for (const q of e.walked.slice(i, ahead)) e.path.push(q)
        feet = e.walked[ahead - 1]
        i = ahead - 1 // the next round: he's at e.walked[ahead] already
        continue
      }
    }
    if (!steve.bot.entity.position.floored().equals(p)) {
      console.log(`[body] mine: couldn't get down his mine past ${feet}`)
      why = 'blocked_mine'
      break
    }
    await takeOreBeside(e, nextStep(feet, e.way, down), down) // ore left in its walls last time
    feet = p
    e.path.push(p)
    e.bottom = p
    if (e.room && p.equals(new Vec3(...e.room.stand)) && storable().length) await unload(e) // passing his room
    const branched = await atCorridor(e, p, ours) // side tunnels he hasn't dug yet
    if (steve.errand !== e) return keep(e)
    if (branched) { why = branched; break }
    if (e.branchCount >= BRANCHES) { why = 'tunnel_end'; break } // enough for one visit: no need to walk on down
  }
  for (;;) {
    if (why !== 'done') break // couldn't get down his old mine
    const down = feet.y > e.y // the stairs, then the tunnel along the bottom
    if (!down && (got(e) >= e.want || e.tunnel >= e.tunnelTo || e.branchCount >= BRANCHES)) { why = got(e) >= e.want ? 'done' : 'tunnel_end'; break }
    if (!down && e.deadEnd) { // the corridor can't go on: only its side tunnels were left
      why = e.branchCount ? 'tunnel_end' : 'dead_end'
      if (!e.branchCount) e.ended = 'dead_end'
      break
    }
    if (e.stop) { why = e.stop; break }
    await waitOutFight()
    if (steve.errand !== e) return keep(e)
    if (steve.bot.health <= RETREAT_HP) { why = 'hurt'; break }
    if (steve.bot.inventory.emptySlotCount() <= UNLOAD_AT) {
      const emptied = await emptyPockets(e, feet)
      if (steve.errand !== e) return keep(e)
      if (emptied !== 'done') { why = emptied; break }
    }
    if (steve.bot.inventory.emptySlotCount() === 0) { why = 'full'; break }
    if (inTheDark() && !have('torch')) { why = 'dark'; break }
    if (down && e.start.y - feet.y >= MAX_STEPS) { why = 'too_far'; break } // the whole staircase, not just this visit's
    const step = nextStep(feet, e.way, down)
    const danger = unsafe(step, ours)
    if (danger) { why = danger; console.log(`[body] mine: stopping at ${feet}: ${danger} ahead`); break }
    const holes = openings(step, ours)
    const dug = await clearStep(e, step, holes)
    if (dug !== 'done') { why = dug; break }
    try {
      if (!await withHands(() => stepTo(step.feet, false))) {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(step.feet.x, step.feet.y, step.feet.z)), 15000)
      }
      // The pathfinder "succeeds" when it finds no path at all: gravel fell back into a step, he never
      // moved, and every step after was dug out of reach (the server ignored them) down to a made-up y 19.
      if (!steve.bot.entity.position.floored().equals(step.feet)) throw new Error(`still at ${steve.bot.entity.position.floored()}`)
    } catch (err) {
      if (steve.fighting) continue // a mob: the same step again after the fight
      why = 'stuck'
      console.log(`[body] mine: couldn't step down to ${step.feet}: ${err.message}`)
      break
    }
    await takeOreBeside(e, step, down)
    if (!await backTo(step.feet)) { why = 'stuck'; console.log(`[body] mine: couldn't get back onto his step at ${step.feet}`); break }
    if (!down) await takeFloorOre(e, feet) // behind him now: he isn't standing on it
    feet = step.feet
    e.path.push(feet)
    if (down) e.steps++
    else e.tunnel++
    e.bottom = feet
    const branched = await atCorridor(e, feet, ours) // nothing on the stairs; on the corridor from its foot
    if (steve.errand !== e) return keep(e)
    if (branched) { why = branched; break }
  }
  console.log(`[body] mine: ${why} at ${feet} after ${e.steps} steps; back up`)
  if (DEAD_END.has(why)) { // no further that way
    if (feet.y > e.y) e.ended = why // on the stairs: the next one is a new mine
    else e.deadEnd = why // the corridor: the side tunnels along it are still to dig
  }
  if (e.steps || e.tunnel || e.ended || e.deadEnd || e.branchCount) remember(e)
  const out = await upTheStairs(e)
  const found = {}
  for (const n of ORE_DROPS) if (count([n]) > e.found[n]) found[n] = count([n]) - e.found[n]
  finishErrand(why, { depth: feet.y, steps: e.steps, tunnel: e.tunnel, walked: e.walked.length, sealed: e.sealed, found, block: e.blocked, start: [e.start.x, e.start.y, e.start.z], stored: e.stored, room: e.room ? (e.roomBuilt ? 'built' : 'had') : null, out, branches: e.branchCount, ended: e.ended ?? null })
}

// Where along the corridor his room goes when his pockets fill `t` blocks along it: the nearest place
// at or behind him 1 past a branch's. Branches leave the corridor every 3 blocks (t = 3, 6, 9...), so
// between two branch openings there are 2 blocks of corridor wall (t = 4 and 5): the room is 2 long
// and fits there exactly, starting 1 past a branch, without blocking either one.
function roomAlong (t) {
  return t <= 0 ? t : t - ((t % 3) + 2) % 3
}

// How far along the corridor `p` is (blocks from the foot of the stairs, the way the mine goes).
function along (e, p) {
  const [dx, dz] = COMPASS[e.way]
  return (p.x - e.corridor.x) * dx + (p.z - e.corridor.z) * dz
}

// A torch on the corridor's left wall every 9 blocks (1 past a branch's place, so no branch digs its
// wall away), whatever the light: the branches' torches lit the corridor and it got none, and
// torches on the left going in are how players find the way out.
const TORCH_EVERY = 9
async function corridorTorch (e, feet) {
  if (along(e, feet) % TORCH_EVERY !== 4 || !have('torch')) return
  const left = rightOf(e.way).scaled(-1)
  const at = feet.offset(0, 1, 0)
  if (/torch/.test(steve.bot.blockAt(at)?.name ?? '')) return
  const wall = steve.bot.blockAt(at.plus(left))
  if (!wall || wall.boundingBox !== 'block' || steve.bot.blockAt(at)?.name !== 'air') return
  try {
    await withHands(async () => {
      await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === 'torch'), 'hand')
      await steve.bot.placeBlock(wall, left.scaled(-1))
    })
    markTorch(at)
    console.log(`[body] mine: torch on the corridor's left wall at ${at}`)
  } catch (err) { console.log(`[body] mine: corridor torch at ${at}: ${err.message}`) }
}

// On the corridor at `feet`: the side tunnels there he hasn't dug, each in and back out, emptying his
// pockets into his mine room between them when they fill. -> why the errand ends, or null to go on.
async function atCorridor (e, feet, ours) {
  if (feet.y !== e.y) return null
  const t = along(e, feet)
  await corridorTorch(e, feet)
  for (const site of branchSites(t)) {
    const key = `${t}${site.side}`
    if (e.branches.has(key)) continue
    if (e.y + site.level - 1 <= BEDROCK) continue // its floor would be bedrock (a redstone mine's lower level)
    if (got(e) >= e.want) return 'done'
    if (e.branchCount >= BRANCHES) return null
    let why = await digBranch(e, feet, site.side === 'L' ? LEFT[e.way] : RIGHT[e.way], site.level, ours)
    if (why === 'pockets') { // full: emptied, and that branch again (what he dug of it is open)
      const emptied = await emptyPockets(e, feet)
      if (emptied !== 'done') return emptied
      why = await digBranch(e, feet, site.side === 'L' ? LEFT[e.way] : RIGHT[e.way], site.level, ours)
      if (why === 'pockets') return 'full'
    }
    if (ENDS_ERRAND.has(why) || (e.stop && why === e.stop)) return why
    e.branches.add(key) // done, or as far as it could go (water, a cave...)
    e.branchCount++
    console.log(`[body] mine: branch ${key} (${site.level > 0 ? 'up' : site.level < 0 ? 'down' : 'level'}): ${why}`)
  }
  return null
}

// One side tunnel from the corridor at `corner`, going `way`, to `level` (see branchStep), and back to
// the corner. -> 'end' (dug all of it), why it stopped short (water, a cave: that branch is done),
// 'pockets' (full: back to empty them first), or why the errand ends (see ENDS_ERRAND).
async function digBranch (e, corner, way, level, ours) {
  const path = [corner]
  let feet = corner
  let why = 'end'
  for (let i = 0; i < BRANCH; i++) {
    if (e.stop) { why = e.stop; break }
    await waitOutFight()
    if (steve.errand !== e) return 'gone'
    if (steve.bot.health <= RETREAT_HP) { why = 'hurt'; break }
    if (got(e) >= e.want) { why = 'done'; break }
    if (steve.bot.inventory.emptySlotCount() <= UNLOAD_AT) { why = 'pockets'; break }
    if (inTheDark() && !have('torch')) { why = 'dark'; break }
    const step = branchStep(feet, way, i, level)
    const danger = unsafe(step, ours)
    if (danger) { why = danger; break }
    const dug = await clearStep(e, step, openings(step, ours))
    if (dug !== 'done') { why = dug; break }
    if (!await withHands(() => stepTo(step.feet, Boolean(step.up))) && !await walkTo(step.feet, 15000)) { why = 'stuck'; break }
    const down = !step.up && step.feet.y < feet.y
    await takeOreBeside(e, step, down, way, path, branchFloors(step.feet, way, i + 1, level))
    if (!await backTo(step.feet)) { why = 'stuck'; break }
    if (step.feet.y === feet.y) await takeFloorOre(e, feet)
    feet = step.feet
    path.push(feet)
  }
  // Back out the way he went in.
  for (let j = path.length - 2; j >= 0; j--) {
    await waitOutFight()
    if (steve.errand !== e) return 'gone'
    if (!await withHands(() => stepTo(path[j], path[j].y > path[j + 1].y))) break
  }
  if (!steve.bot.entity.position.floored().equals(corner) && !await walkTo(corner)) return 'lost_branch'
  return why
}

// The floors of a branch's next few steps after step `i` (where his feet will be after it).
function branchFloors (feet, way, i, level) {
  const floors = []
  for (let k = i; k < Math.min(BRANCH, i + 4); k++) {
    const step = branchStep(feet, way, k, level)
    floors.push(step.floor)
    feet = step.feet
  }
  return floors
}

// The side away from the torches (they go on the left going in): his mine room, and the entrance torch.
function rightOf (way) {
  const [dx, dz] = COMPASS[way]
  return new Vec3(-dz, 0, dx)
}

// The air over his room's chests: his own, not a cave beside the next step.
function inRoom (e, p) {
  return Boolean(e.room) && e.room.chests.some(([x, y, z]) => p.x === x && p.y === y + 1 && p.z === z)
}

function validRoom (room) {
  return room && Array.isArray(room.stand) && Array.isArray(room.chests) && room.chests.length ? room : null
}

// The entrance of his mine, marked so players (and he) can find it: a torch on the ground beside
// the top step, on the right going in (or the left if there's no room for it there). Unless there's
// one already (an old mine from before he marked them gets one too).
async function markEntrance (e) {
  const sides = [rightOf(e.way), rightOf(e.way).scaled(-1)]
  if (!have('torch') || sides.some((side) => /torch$/.test(steve.bot.blockAt(e.start.plus(side))?.name ?? ''))) return
  for (const side of sides) {
    const at = e.start.plus(side)
    const here = steve.bot.blockAt(at)
    const ground = steve.bot.blockAt(at.offset(0, -1, 0))
    if (!here || here.name !== 'air' || !ground || ground.boundingBox !== 'block') continue
    try {
      await withHands(async () => {
        await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === 'torch'), 'hand')
        await steve.bot.placeBlock(ground, new Vec3(0, 1, 0))
      })
    } catch (err) { /* checked below */ }
    await sleep(150)
    if (steve.bot.blockAt(at)?.name !== 'torch') continue
    markTorch(at)
    console.log(`[body] mine: torch at the entrance, ${at}`)
    return
  }
}

// His pockets are nearly full of stone: emptied into his mine room's chests (decision 4). The first
// time, he digs the room here and puts the chests he carries in it; after that he walks back up to it
// and down again. -> 'done', or why he has to stop.
async function emptyPockets (e, feet) {
  if (!storable().length) return 'full' // full of ore and things he keeps: nothing to store
  if (!e.room) {
    if (!have('chest')) return 'no_chest'
    // Not across the way into a branch (his chests once blocked one): along the corridor, the room
    // goes 1 or 2 past a branch's place (branches are every 3), back along it if need be.
    if (feet.y === e.y) {
      const t = along(e, feet)
      const room = roomAlong(t)
      const at = e.path.findIndex((p) => p.y === e.y && along(e, p) === room)
      if (at >= 0 && at !== e.path.length - 1) {
        if (!await walkAlong(e, e.path.length - 1, at)) return 'stuck'
        const built = await buildRoom(e, e.path[at])
        if (built) {
          e.room = built
          e.roomBuilt = true
          if (e.bottom) remember(e)
        }
        const stored = built && steve.bot.entity.position.floored().equals(new Vec3(...built.stand)) ? await unload(e) : 0 // while he's there
        if (!await walkAlong(e, at, e.path.length - 1)) return 'stuck'
        if (!built) return 'no_room'
        return stored ? afterUnload(stored) : emptyPockets(e, feet)
      }
    }
    e.room = await buildRoom(e, feet)
    if (!e.room) return 'no_room'
    e.roomBuilt = true
    if (e.bottom) remember(e) // kept even if he never gets back up
  }
  const stand = new Vec3(...e.room.stand)
  const at = e.path.findIndex((p) => p.equals(stand))
  if (at < 0) return 'full' // his room isn't on his way down (shouldn't happen)
  const back = e.path.length - 1
  if (!await walkAlong(e, back, at)) return 'stuck'
  const stored = await unload(e)
  if (!await walkAlong(e, at, back)) return 'stuck'
  return afterUnload(stored)
}

// Room enough to go on after unloading? Not if it hardly freed any: his pockets full of things he
// doesn't store would send him back to his room every step.
function afterUnload (stored) {
  if (steve.bot.inventory.emptySlotCount() > UNLOAD_AT + 3) return 'done'
  return stored ? 'full' : 'store_full'
}

// The pathfinder to a cell of his mine, once more after a fight (a zombie in the way once made it
// find no path up his stairs, and he stayed down there). -> true there.
async function walkTo (p, ms = 30000) {
  for (let tries = 0; tries < 2; tries++) {
    await waitOutFight()
    try { await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(p.x, p.y, p.z)), ms) } catch (err) {
      console.log(`[body] mine: walking to ${p}: ${err.message}`)
    }
    if (steve.bot.entity.position.floored().equals(p)) return true
    await sleep(2000)
  }
  return false
}

// Back on his step after taking ore (fetching the drops can leave him off it). -> true there.
async function backTo (p) {
  return steve.bot.entity.position.floored().equals(p) || walkTo(p, 20000)
}

// Walks along his mine from e.path[from] to e.path[to], a step at a time, up or down. -> true there.
async function walkAlong (e, from, to) {
  const dir = to < from ? -1 : 1
  for (let i = from + dir; dir < 0 ? i >= to : i <= to; i += dir) {
    await waitOutFight()
    if (steve.errand !== e) return false
    if (await withHands(() => stepTo(e.path[i], e.path[i].y > e.path[i - dir].y))) continue
    await walkTo(e.path[to])
    break
  }
  const ok = steve.bot.entity.position.floored().equals(e.path[to])
  if (!ok) console.log(`[body] mine: couldn't walk along his mine to ${e.path[to]}`)
  return ok
}

// The room: a pocket 2 long and 2 high beside where he stands, on the right going in (the left if
// the right is no good), with a chest on its floor in each of the 2 places. -> {chests, stand} or null.
function roomCells (feet, way, side) {
  const [dx, dz] = COMPASS[way]
  const cells = []
  for (const a of [0, 1]) {
    const base = feet.offset(dx * a + side.x, 0, dz * a + side.z)
    cells.push(base.offset(0, 1, 0), base) // top first
  }
  return cells
}

async function buildRoom (e, feet) {
  const ours = (p) => own(e, p)
  for (const side of [rightOf(e.way), rightOf(e.way).scaled(-1)]) {
    const room = { cells: roomCells(feet, e.way, side), floor: null }
    if (unsafe(room, ours)) continue
    if (room.cells.some((c) => { const b = steve.bot.blockAt(c); return !b || (b.boundingBox !== 'empty' && !mayBreak(b)) })) continue
    const dug = await clearStep(e, room, openings(room, ours))
    if (dug !== 'done') { console.log(`[body] mine: couldn't dig his room beside ${feet}: ${dug}`); continue }
    const chests = []
    for (const cell of room.cells.filter((c, i) => i % 2)) { // the lower ones
      if (have('chest') && await placeChest(e, cell, side)) chests.push([cell.x, cell.y, cell.z])
    }
    if (!chests.length) return null
    console.log(`[body] mine: dug his room beside ${feet}, ${chests.length} chest${chests.length > 1 ? 's' : ''}`)
    return { chests, stand: [feet.x, feet.y, feet.z] }
  }
  return null
}

// A chest on the floor of his room at `cell` (an old ore hole under it filled first: one stopped the
// first chest going in), facing the corridor: he faces `side` (into the room) as he puts it down, and
// doesn't turn to look at where it goes (two chests put down looking diagonally faced different ways
// and didn't join into a double chest). -> true once it's there.
async function placeChest (e, cell, side) {
  let floor = steve.bot.blockAt(cell.offset(0, -1, 0))
  if (floor && floor.boundingBox === 'empty' && !LIQUID.test(floor.name)) {
    await seal(e, { at: floor.position, from: floor.position.offset(0, -1, 0), why: 'hole' })
    floor = steve.bot.blockAt(cell.offset(0, -1, 0))
  }
  if (!floor || floor.boundingBox !== 'block' || steve.bot.blockAt(cell)?.name !== 'air') return false
  try {
    await withHands(async () => {
      await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === 'chest'), 'hand')
      await steve.bot.look(Math.atan2(-side.x, -side.z), -0.8, true)
      await steve.bot._placeBlockWithOptions(floor, new Vec3(0, 1, 0), { swingArm: 'right', forceLook: 'ignore' })
    })
  } catch (err) { console.log(`[body] mine: placing a chest at ${cell}: ${err.message}`) }
  await sleep(200)
  if (steve.bot.blockAt(cell)?.name !== 'chest') return false
  markChest(cell)
  return true
}

// A room with one chest gets its second when he has one with him.
async function secondChest (e) {
  if (e.room.chests.length >= 2 || !have('chest')) return
  const stand = new Vec3(...e.room.stand)
  const has = (c) => e.room.chests.some(([x, y, z]) => c.x === x && c.y === y && c.z === z)
  for (const side of [rightOf(e.way), rightOf(e.way).scaled(-1)]) {
    const spots = roomCells(stand, e.way, side).filter((c, i) => i % 2)
    if (!spots.some(has)) continue
    for (const cell of spots.filter((c) => !has(c))) {
      if (e.corridor && cell.y === e.y && along(e, cell) % 3 === 0) continue // a branch's way in
      if (await placeChest(e, cell, side)) {
        e.room.chests.push([cell.x, cell.y, cell.z])
        console.log(`[body] mine: a second chest in his room, at ${cell}`)
        remember(e)
      }
    }
    return
  }
}

// What he'd store: his stacks of stone and earth, less the KEEP he seals with.
function storable () {
  const keep = SEALS.find((n) => have(n) >= KEEP) ?? SEALS.filter((n) => have(n)).sort((a, b) => have(b) - have(a))[0] // cobblestone first
  return STORE.map((name) => [name, have(name) - (name === keep ? KEEP : 0)]).filter(([, n]) => n > 0)
}

// Into the room's chests. -> how many he stored.
async function unload (e) {
  await secondChest(e)
  let stored = 0
  for (const c of e.room.chests) {
    const todo = storable()
    if (!todo.length) break
    const block = steve.bot.blockAt(new Vec3(...c))
    if (!block || !/chest$/.test(block.name)) continue
    const before = Object.fromEntries(todo.map(([name]) => [name, have(name)]))
    await withHands(async () => {
      let box
      try {
        box = await withTimeout(steve.bot.openContainer(block), 5000)
        for (const [name, n] of todo) {
          try { await box.deposit(steve.bot.registry.itemsByName[name].id, null, n) } catch (err) { /* chest full */ }
        }
        await sleep(300)
      } catch (err) {
        console.log(`[body] mine: couldn't open his chest at ${c}: ${err.message}`)
      } finally {
        box?.close()
      }
    })
    await sleep(200) // his pockets as the server has them, once the chest is shut
    for (const [name, n] of Object.entries(before)) {
      const put = n - have(name)
      if (put > 0) { e.stored[name] = (e.stored[name] || 0) + put; stored += put }
    }
  }
  console.log(`[body] mine: stored ${stored} blocks in his room`)
  return stored
}

// Dig the step's cells, top first. Sand or gravel above drops into the hole: dug again until it stops.
function got (e) {
  return Math.max(0, count(e.items) - e.before)
}

// Dig the step, then look again: sand or gravel from above can drop into it after the block under it
// is gone (in the playtest a step was left full of gravel). Dug again until it stays clear.
async function clearStep (e, step, holes = []) {
  for (let round = 0; round < 4; round++) {
    const dug = await digStep(e, step, holes)
    if (dug !== 'done') return dug
    await sleep(500)
    if (step.cells.every((c) => steve.bot.blockAt(c)?.boundingBox === 'empty')) return 'done'
    console.log(`[body] mine: something fell into the step at ${step.feet}: digging it out again`)
  }
  return 'stuck'
}

async function digStep (e, step, holes) {
  for (const cell of step.cells) {
    for (const hole of holes.filter((h) => h.from.equals(cell))) {
      const now = steve.bot.blockAt(hole.at)
      if (now && now.boundingBox === 'block' && !LIQUID.test(now.name)) continue // sealed already
      if (!hole.fixed || !await seal(e, hole)) {
        console.log(`[body] mine: couldn't seal the ${hole.why} at ${hole.at}`)
        return hole.why
      }
    }
    for (let tries = 0; tries < 12; tries++) {
      if (e.stop) return e.stop
      const block = steve.bot.blockAt(cell)
      if (!block) return 'unloaded'
      if (block.boundingBox === 'empty') break
      if (steve.bot.entity.position.offset(0, 1.6, 0).distanceTo(cell.offset(0.5, 0.5, 0.5)) > 4.5) return 'stuck' // out of reach
      if (inSpawnArea(cell)) return 'spawn' // the server won't let him (it looked like a "sandstone wall")
      if (!mayBreak(block)) {
        console.log(`[body] mine: not digging ${block.name} at ${cell} (built, or not natural)`)
        if (nearBuilt(cell)) return 'built'
        e.blocked = block.name
        return 'blocked'
      }
      if (!block.canHarvest(steve.bot.pathfinder.bestHarvestTool(block)?.type ?? null)) {
        // Ore in his way that his pickaxe can't take (iron with a wooden one): dug through, as a player
        // would, though it drops nothing. Stopping for a better pickaxe sent him back with the one he
        // had (it's enough for coal) to the same ore, again and again.
        if (/(diamond|emerald)_ore$/.test(block.name)) { // never broken with the wrong pickaxe: lost for good
          e.blocked = block.name
          console.log(`[body] mine: ${block.name} at ${cell} and no pickaxe to take it: left for a player`)
          return 'treasure'
        }
        if (!/_ore$/.test(block.name) || !PICKAXES.some((n) => have(n))) {
          e.blocked = block.name
          return 'need_tool'
        }
        console.log(`[body] mine: digging through the ${block.name} at ${cell}: his pickaxe can't take it`)
      }
      await withHands(async () => {
        await holdToolFor(block)
        await steve.bot.dig(block, true)
      })
      dugOut(e, cell)
      if (FALLS.test(block.name)) await sleep(400) // the next one above falls in
      else if (await putBack(cell, block.name)) {
        console.log(`[body] mine: the server put the ${block.name} at ${cell} back: he can't break blocks here`)
        return 'refused'
      }
    }
  }
  await sleep(150) // the drops land where he's about to step
  return 'done'
}

// Seal an opening with a block of stone or earth he carries, placed against the far face of the cell
// he's about to dig (it's still solid), or else against any solid block beside the hole that he can
// reach (fetching a drop once dug out the block a hole was to be sealed against). -> true once solid.
async function seal (e, hole) {
  const item = SEALS.find((n) => have(n))
  if (!item) return false
  const eyes = steve.bot.entity.position.offset(0, 1.6, 0)
  const against = [hole.from, ...AROUND.map(([x, y, z]) => hole.at.offset(x, y, z))]
    .map((p) => steve.bot.blockAt(p))
    .filter((b) => b && b.boundingBox === 'block' && eyes.distanceTo(b.position.offset(0.5, 0.5, 0.5)) <= REACH)
  for (const block of against) {
    try {
      await withHands(async () => {
        await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === item), 'hand')
        await steve.bot.placeBlock(block, hole.at.minus(block.position))
      })
      break
    } catch (err) {
      console.log(`[body] mine: placing ${item} at ${hole.at}: ${err.message}`)
    }
  }
  await sleep(150)
  const now = steve.bot.blockAt(hole.at)
  if (!now || now.boundingBox !== 'block' || LIQUID.test(now.name)) return false
  markSealed(hole.at)
  e.sealed++
  console.log(`[body] mine: sealed the ${hole.why} at ${hole.at} with ${item}`)
  return true
}

// Ore showing in the walls, floor or roof of the step he's on (decision 5: any ore in his own tunnel):
// dug while he's beside it. Not his floor, or on the stairs the step behind it (the way back), and
// not ore with water or lava next to it (taking it would let that in).
// Through his own old ore holes too (`own`), a few deep: the rest of a vein behind ore he took before.
function oreBeside (step, way, blockAt = (p) => steve.bot.blockAt(p), down = true, own = () => false) {
  const [dx, dz] = COMPASS[way]
  const inStep = new Set(step.cells.map(String))
  const stairs = new Set([step.feet.offset(0, -1, 0), ...(down ? [step.feet.offset(-dx, 0, -dz)] : [])].map(String))
  const seen = new Set(inStep)
  const ore = []
  let edge = step.cells
  for (let depth = 0; depth < 3 && edge.length; depth++) {
    const next = []
    for (const cell of edge) {
      for (const [x, y, z] of AROUND) {
        const p = cell.offset(x, y, z)
        const key = String(p)
        if (stairs.has(key) || seen.has(key)) continue
        seen.add(key)
        const b = blockAt(p)
        if (b && b.boundingBox === 'empty' && own(p)) next.push(p) // one of his old holes: look beyond it
        if (!b || !/_ore$/.test(b.name)) continue
        const wet = AROUND.some(([a, c, d]) => LIQUID.test(blockAt(p.offset(a, c, d))?.name ?? ''))
        if (!wet) ore.push(b)
      }
    }
    edge = next
  }
  return ore
}

// A block he dug in his mine: his own, this errand and the next (an old ore hole beside his stairs
// once stopped him as a "cave" when he came back to carry on).
function dugOut (e, p) {
  e.dug.add(String(p))
  markDug(p)
}
const own = (e, p) => e.dug.has(String(p)) || marks.dug.has(String(p))

// Each ore beside his step, and the rest of its vein: the ore touching it, and so on, as far as he can
// reach from where he stands (he left most of a coal vein in the wall, taking only the blocks that
// touched his stairs). Never the floor of a step (his way in and out), nor ore beside water or lava.
async function takeOreBeside (e, step, down, way = e.way, path = [], ahead = null) {
  const floors = new Set([...e.path, ...path, step.feet].map((p) => String(p.offset(0, -1, 0))))
  // And the floors of the next few steps (fetching a drop once dug one out, and he fell in): `ahead`
  // in a branch (it climbs or drops), else down his stairs and along the corridor.
  if (ahead) for (const f of ahead) floors.add(String(f))
  else {
    let feet = step.feet
    for (let i = 0; i < 4; i++) {
      const next = nextStep(feet, way, feet.y > e.y)
      floors.add(String(next.floor))
      feet = next.feet
    }
  }
  let took = 0
  for (const block of oreBeside(step, way, undefined, down, (p) => own(e, p))) took += await takeVein(e, block, floors)
  await sleep(300) // the drops come to him
  if (took) await fetchDrops(e, step.feet, floors)
}

// Drops from ore deeper in the wall land in holes 1 block high that he can't get into, out of his
// reach (16 coal ore in a probe gave 4 coal). He digs his way to each through the stone, as a player
// would (the pathfinder, allowed to break natural blocks but never a step's floor), then comes back.
async function fetchDrops (e, back, floors) {
  const me = steve.bot.entity.position
  // Not down holes under his floor: he dug himself down after coal under his stairs and couldn't get back.
  const drops = Object.values(steve.bot.entities).filter((en) => en.name === 'item' && en.position.distanceTo(me) < 7 &&
    en.position.y >= back.y - 1 && ORE_DROPS.includes(en.getDroppedItem?.()?.name))
  if (!drops.length) return
  const moves = steve.bot.pathfinder.movements
  const guard = (b) => (floors.has(String(b.position)) || !mayBreak(b)) ? 100 : 0
  const dug = (b) => dugOut(e, b.position) // his own: not a cave beside his stairs later
  moves.canDig = true
  moves.exclusionAreasBreak.push(guard)
  steve.bot.on('diggingCompleted', dug)
  try {
    for (const drop of drops) {
      if (!drop.isValid || e.stop) continue
      const p = drop.position
      try {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(p.x, p.y, p.z, 1)), 15000)
        await sleep(400)
      } catch (err) { /* left: on to the next */ }
    }
    // Back the way he dug (still allowed to dig: without it there was no way back up to his step).
    if (!steve.bot.entity.position.floored().equals(back)) {
      try {
        await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(back.x, back.y, back.z)), 20000)
      } catch (err) { console.log(`[body] mine: back to his step at ${back}: ${err.message}`) }
    }
  } finally {
    moves.canDig = false
    moves.exclusionAreasBreak.splice(moves.exclusionAreasBreak.indexOf(guard), 1)
    steve.bot.removeListener('diggingCompleted', dug)
  }
}

// -> how many ore blocks he took.
async function takeVein (e, first, floors) {
  const eyes = steve.bot.entity.position.offset(0, 1.6, 0)
  const todo = [first.position]
  const seen = new Set([String(first.position)])
  let n = 0
  while (todo.length && n < VEIN && !e.stop) {
    const p = todo.shift()
    const block = steve.bot.blockAt(p)
    if (!block || !/_ore$/.test(block.name) || floors.has(String(p))) continue
    if (eyes.distanceTo(p.offset(0.5, 0.5, 0.5)) > REACH) continue
    if (AROUND.some(([x, y, z]) => LIQUID.test(steve.bot.blockAt(p.offset(x, y, z))?.name ?? ''))) continue
    if (!await takeOre(e, block)) continue
    n++
    for (const [x, y, z] of AROUND) {
      const next = p.offset(x, y, z)
      if (!seen.has(String(next))) { seen.add(String(next)); todo.push(next) }
    }
  }
  return n
}

async function takeOre (e, block) {
  if (e.stop || !mayBreak(block)) return false
  if (!block.canHarvest(steve.bot.pathfinder.bestHarvestTool(block)?.type ?? null)) return false // iron with a wooden pickaxe: left
  try {
    await withHands(async () => {
      await holdToolFor(block)
      await steve.bot.dig(block, true)
    })
    dugOut(e, block.position)
    console.log(`[body] mine: took the ${block.name} at ${block.position}`)
    return true
  } catch (err) {
    console.log(`[body] mine: couldn't take the ${block.name} at ${block.position}: ${err.message}`)
    return false
  }
}

// Ore in the tunnel floor he just walked over: taken, and the hole filled again so the way back stays
// level (unless there's water or lava next to it: left).
async function takeFloorOre (e, feet) {
  const at = feet.offset(0, -1, 0)
  const block = steve.bot.blockAt(at)
  if (!block || !/_ore$/.test(block.name)) return
  if (AROUND.some(([x, y, z]) => LIQUID.test(steve.bot.blockAt(at.offset(x, y, z))?.name ?? ''))) return
  // Over a cave it stays: taken, the hole would open into it (seal only places against solid blocks).
  const below = steve.bot.blockAt(at.offset(0, -1, 0))
  if (!below || below.boundingBox !== 'block') return
  if (!await takeOre(e, block)) return
  await sleep(300)
  if (!await seal(e, { at, from: below.position, why: 'hole' })) console.log(`[body] mine: couldn't fill the ore hole in his floor at ${at}`)
}

// The server undid his dig (spawn protection, or a plugin's claim): a moment later the block is
// back. Falling blocks are left out: sand or gravel dropping into the hole looks the same.
async function putBack (cell, name) {
  await sleep(300)
  return steve.bot.blockAt(cell)?.name === name
}

// Back up the way he came, a step at a time (stepTo): the pathfinder once took too long to find the
// way up a single step. If a step fails (a mob in
// the way), the pathfinder takes him the rest of the way.
// -> true if he got out.
async function upTheStairs (e) {
  await upAndOut(e)
  await steve.bot.look(steve.bot.entity.yaw, 0).catch(() => {}) // out: eyes front (he stood gazing at the sky)
  return steve.bot.entity.position.floored().distanceTo(e.start) < 2
}

async function upAndOut (e) {
  const at = steve.bot.entity.position.floored()
  if (at.equals(e.start)) return
  let here = e.path.findIndex((p) => p.equals(at))
  if (here < 0) { // off his path (a fight moved him): to the nearest step of it first, then up from there
    const near = e.path.map((p, i) => [p.distanceTo(at), i]).sort((a, b) => a[0] - b[0])[0]
    if (near && await walkTo(e.path[near[1]], 30000)) here = near[1]
  }
  if (here >= 0) {
    const stand = e.room && new Vec3(...e.room.stand)
    for (let i = here - 1; i >= 0; i--) {
      await waitOutFight()
      if (!await withHands(() => stepTo(e.path[i], e.path[i].y > e.path[i + 1].y))) break
      if (stand && e.path[i].equals(stand) && storable().length) await unload(e) // passing his room on the way out
    }
  }
  if (steve.bot.entity.position.floored().equals(e.start)) return
  if (!await walkTo(e.start, 120000)) console.log("[body] mine: couldn't walk back up out of his mine")
}

// Not while he's putting up a torch (it turns him to the wall, and the pickaxe in his hand once went
// up instead of the torch); torches go up between blocks.
async function withHands (fn) {
  await handsFree()
  steve.hands = 'tool'
  try {
    return await fn()
  } finally {
    steve.hands = null
  }
}

// Walks straight onto the next step (jumping up it, going back up): the pathfinder took seconds to
// plan each one-block step. Steered onto the middle of the step, forward or back each tick: going
// down nothing ahead stops him (the next step is open), and he once ran on 5 steps past his place.
async function stepTo (to, up) {
  const bot = steve.bot
  const at = () => bot.entity.position.floored()
  if (at().equals(to)) return true
  await bot.lookAt(to.offset(0.5, 1.6, 0.5), true)
  const [fx, fz] = [-Math.sin(bot.entity.yaw), -Math.cos(bot.entity.yaw)] // the way he faces
  const until = Date.now() + 3000
  bot.setControlState('jump', up)
  while (Date.now() < until) {
    const p = bot.entity.position
    const ahead = (to.x + 0.5 - p.x) * fx + (to.z + 0.5 - p.z) * fz // how far the middle of the step is in front of him
    if (at().equals(to) && bot.entity.onGround && Math.abs(ahead) < 0.3) break
    bot.setControlState('forward', ahead > 0.15)
    bot.setControlState('back', ahead < -0.15)
    if (at().y >= to.y) bot.setControlState('jump', false) // up the step
    await sleep(50)
  }
  bot.clearControlStates()
  await sleep(100)
  return at().equals(to)
}

function report (e, reason, extra) {
  const got = Math.max(0, count(e.items || []) - (e.before || 0))
  console.log(`[body] mine ${reason}: ${got} ${e.item}`)
  emit({ type: 'errand_done', reason, item: e.item, got, want: e.want, mine: true, ...extra })
}

// Saves this mine (see loadMines): a new one, or how far an old one goes now.
// The errand ended under him (he died, or the body restarted): what this visit dug is kept all the same.
function keep (e) {
  if (e.steps || e.tunnel || e.branchCount || e.roomBuilt) remember(e)
}

function remember (e) {
  let mines = loadMines()
  const at = [e.start.x, e.start.y, e.start.z]
  mines = mines.filter((m) => String(m.start) !== String(at) || m.way !== e.way) // the same mine, dug again
  // Not where this visit stopped if that's short of where it went before (he stops walking down once
  // he's dug his branches, and the mine once came out shorter, then ended with branches still to dig).
  const bottom = further(e.start, e.way, e.deepest, e.bottom)
  mines.push({ start: at, way: e.way, y: e.y, bottom: bottom && [bottom.x, bottom.y, bottom.z], item: e.item, room: e.room ?? undefined, branches: [...e.branches], deadEnd: e.deadEnd ?? undefined, ended: e.ended, when: Date.now() })
  try {
    fs.mkdirSync(path.dirname(MINES_FILE), { recursive: true })
    fs.writeFileSync(MINES_FILE, JSON.stringify(mines, null, 1))
  } catch (err) { console.log('[body] could not save his mines:', err.message) }
}

module.exports = { branchFloors, corridorStart, further, roomAlong, branchSites, branchStep, clearWay, groundNear, mineFor, minePath, nextStep, openings, oreBeside, rightOf, roomCells, startMine, stepTo, unsafe }
