// Our convention: creeper craters get filled. When a creeper blows up near Steve, he picks up
// what it dropped and fills the hole with dirt from his inventory, bottom up, to the level of the
// ground around it (it greens over from the grass next to it). Then he goes back to what he was
// doing. Only holes open to the sky and away from anything built: a hole in a house wall is for
// its owner to mend, and a crater down a cave is the cave's.

const { Vec3 } = require('vec3')
const steve = require('../steve')
const { become, doing, withWhom } = require('../activity')
const { finishErrand } = require('./index')
const { collectAround } = require('./pickup')
const { FREE, placeBlockAt } = require('./place')
const { isGround, keepProtectionFresh, nearBuilt } = require('./protect')
const { emit } = require('../link')
const { every, sleep } = require('../util')
const { have, openToSky } = require('../world')

const HEAR = 32 // explosions further from him than this are someone else's business
const CREEPER_NEAR = 3 // a creeper this close to the blast set it off (not a player's TNT)
const HOLE = 4 // how far out from the blast the crater may reach (a creeper's blast is 3)
const RING = 6 // where he looks for the lie of the ground around it
const SLOPE_SCAN = 10 // how far up or down from the blast he looks for that ground (hillsides)
const DEEPEST = 6 // how far below the blast he fills
const MAX_CELLS = 120 // more is not a creeper's crater
const REMEMBER_MS = 20 * 60 * 1000 // a crater he couldn't fill yet (no dirt, busy) waits this long
const DIRT = 'dirt'

const BEFORE = 5 // how far around the blast he remembers the ground as it was
const craters = [] // { center: Vec3, at, before: [Vec3] (ground there before the blast), needsDirt }

function installCraters () {
  steve.bot._client.on('explosion', heardExplosion)
  steve.bot.on('physicsTick', craterTick)
}

function heardExplosion (packet) {
  const c = packet.center
  if (!c || !packet.blockCount) return // nothing was broken
  const center = new Vec3(c.x, c.y, c.z)
  if (center.distanceTo(steve.bot.entity.position) > HEAR) return
  const creeper = Object.values(steve.bot.entities).some((en) => en.name === 'creeper' &&
    en.position.distanceTo(center) < CREEPER_NEAR)
  if (!creeper) return
  const before = groundBefore(center)
  console.log(`[body] a creeper blew up at ${center.floored()} (${before.length} ground blocks around it)`)
  craters.push({ center, at: Date.now(), before })
}

// The server says "explosion" before it sends the blocks the blast broke, so at that moment his
// view of the world still has the ground as it was: he notes where it was solid, and later fills
// exactly what's gone. (Guessing the ground from around the hole left pits on a terraced hill.)
function groundBefore (center) {
  const c = center.floored()
  const solid = []
  for (let dx = -BEFORE; dx <= BEFORE; dx++) {
    for (let dy = -BEFORE; dy <= BEFORE; dy++) {
      for (let dz = -BEFORE; dz <= BEFORE; dz++) {
        if (dx * dx + dy * dy + dz * dz > BEFORE * BEFORE) continue
        const b = steve.bot.blockAt(c.offset(dx, dy, dz))
        if (b && isGround(b.name)) solid.push(b.position)
      }
    }
  }
  return solid
}

// When he's free (standing about or with a player, not fighting or busy), the nearest crater he
// has dirt for.
const craterTick = every(1000, () => {
  const now = Date.now()
  for (let i = craters.length - 1; i >= 0; i--) if (now - craters[i].at > REMEMBER_MS) craters.splice(i, 1)
  if (!craters.length || steve.errand || steve.fighting || steve.retreating || steve.swimming) return
  if (!(doing('idle') || doing('following'))) return
  const here = steve.bot.entity.position
  const near = craters.filter((c) => c.center.distanceTo(here) <= HEAR && now - c.at > 2000 && // let it settle
    (!c.needsDirt || have(DIRT)))
  if (!near.length) return
  const crater = near.sort((a, b) => a.center.distanceTo(here) - b.center.distanceTo(here))[0]
  craters.splice(craters.indexOf(crater), 1)
  startFilling(crater)
})

function startFilling (crater) {
  const buddy = withWhom() // back to them afterwards
  const placed = []
  let planned = 0
  steve.errand = {
    item: DIRT,
    items: [DIRT],
    targets: new Set(),
    stop: null,
    doing: 'filling a creeper crater',
    report: (reason, extra) => {
      console.log(`[body] crater ${reason}: ${placed.length} of ${planned} dirt`)
      if (buddy && doing('idle')) become('following', { username: buddy })
      if (reason === 'no_dirt' || reason === 'out_of_dirt') {
        const told = crater.needsDirt
        craters.push({ ...crater, needsDirt: true }) // back to it when he has some
        if (told) return // he's said so already
      }
      emit({ type: 'crater', reason, placed: placed.length, left: planned - placed.length, username: buddy || '', ...extra })
    }
  }
  become('working')
  fill(steve.errand, crater, placed, (n) => { planned = n })
    .catch((err) => finishErrand('error', { error: err.message }))
}

async function fill (e, crater, placed, plan) {
  await collectAround(crater.center, RING) // what the blast dropped: dirt, mostly
  if (steve.errand !== e) return
  if (e.stop) return finishErrand(e.stop)
  keepProtectionFresh()
  const cells = planCrater(crater.center, crater.before)
  plan(cells.length)
  if (!cells.length) return finishErrand('nothing_to_fill')
  if (!have(DIRT)) return finishErrand('no_dirt')
  console.log(`[body] filling a crater: ${cells.length} dirt`)
  let todo = cells
  while (todo.length) {
    const later = []
    for (const cell of todo) {
      if (e.stop) return finishErrand(e.stop)
      if (steve.errand !== e) return
      if (!have(DIRT)) return finishErrand('out_of_dirt')
      if (!FREE.has(steve.bot.blockAt(cell)?.name)) continue // something got there first
      if (await placeBlockAt(cell, DIRT)) placed.push(cell)
      else if (!steve.fighting) later.push(cell)
      await sleep(50)
    }
    if (later.length === todo.length) return finishErrand('stuck')
    todo = later // the blocks placed since may give those something to go against
  }
  finishErrand('done')
}

// The top of the natural ground in this column, near height y; null if there's none.
function groundTop (x, z, y) {
  for (let top = y + SLOPE_SCAN; top >= y - SLOPE_SCAN; top--) {
    const b = steve.bot.blockAt(new Vec3(x, top, z))
    if (b && isGround(b.name)) return top
  }
  return null
}

// The ground around the blast as a (sloping) plane through the tops of the columns on a ring
// RING out: height = a + b·dx + c·dz. Least squares over the samples (a hillside slopes; one
// flat level left a 2-block drop uphill and a dirt shelf downhill). Null if it's not open ground.
function groundPlane (cx, cy, cz) {
  const samples = []
  for (let i = 0; i < 16; i++) {
    const dx = Math.round(RING * Math.cos(i * Math.PI / 8))
    const dz = Math.round(RING * Math.sin(i * Math.PI / 8))
    const top = groundTop(cx + dx, cz + dz, cy)
    if (top !== null) samples.push([dx, dz, top])
  }
  if (samples.length < 8) return null // a cliff edge, the sea
  // Normal equations for [a, b, c]: M · [a b c] = v.
  const M = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
  const v = [0, 0, 0]
  for (const [dx, dz, t] of samples) {
    const row = [1, dx, dz]
    for (let i = 0; i < 3; i++) {
      v[i] += row[i] * t
      for (let j = 0; j < 3; j++) M[i][j] += row[i] * row[j]
    }
  }
  const det = (m) => m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) -
    m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
  const d = det(M)
  if (Math.abs(d) < 1e-9) return null
  const [a, b, c] = [0, 1, 2].map((k) => det(M.map((r, i) => r.map((x, j) => (j === k ? v[i] : x)))) / d)
  return (dx, dz) => a + b * dx + c * dz
}

// The cells of the crater, lowest first. With the ground as it was before the blast: the blocks
// that were ground and are now empty. Without it, a guess: in each column within HOLE of the blast,
// the air below where the slope around it would be. Never next to anything built.
function planCrater (center, before = null) {
  if (before && before.length) {
    const gone = before.filter((pos) => {
      const b = steve.bot.blockAt(pos)
      return b && FREE.has(b.name) && b.name !== 'water' && !nearBuilt(pos)
    })
    if (gone.length) return gone.length > MAX_CELLS ? [] : gone.sort((a, b) => a.y - b.y)
    // Nothing gone: the blocks had already changed when he looked. Guess instead.
  }
  return guessCrater(center)
}

function guessCrater (center) {
  const cx = Math.floor(center.x)
  const cy = Math.floor(center.y)
  const cz = Math.floor(center.z)
  const ground = groundPlane(cx, cy, cz)
  if (!ground) return []
  const cells = []
  const r = Math.ceil(HOLE)
  for (let dx = -r; dx <= r; dx++) {
    for (let dz = -r; dz <= r; dz++) {
      if (dx * dx + dz * dz > HOLE * HOLE) continue
      // Down the column from where the ground would be to the bottom of the hole.
      // Halfway between two steps of a hillside, the lower one: a 1-block step is natural, a bump isn't.
      for (let y = Math.ceil(ground(dx, dz) - 0.5); y >= cy - DEEPEST; y--) {
        const cell = new Vec3(cx + dx, y, cz + dz)
        const b = steve.bot.blockAt(cell)
        if (!b || !FREE.has(b.name) || b.name === 'water') break
        if (!openToSky(cell) || nearBuilt(cell)) break
        cells.push(cell)
      }
    }
  }
  if (cells.length > MAX_CELLS) return [] // not a creeper's crater
  return cells.sort((a, b) => a.y - b.y)
}

module.exports = { groundBefore, installCraters, planCrater }
