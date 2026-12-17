// Our convention: in caves, torches go on the left wall going in. Coming out they're on your
// right, so they point the way home. Steve lights the way on a cave errand whenever it's dark
// where he is, from the torches he carries. The light decides: no torch where a torch, lava or
// glowing blocks already light the way, and the next one where the last one's light fades.

const { Vec3 } = require('vec3')
const steve = require('../steve')
const { markTorch } = require('../marks')
const { every } = require('../util')
const { have, openToSky } = require('../world')

// Light below this (from the sky, or from torches and lava) is dark enough to light. A torch's light
// is 14 beside it and one less each block away, so the next goes up about 10 blocks on: enough to
// see the way by (mobs only spawn in complete darkness).
const DARK = 4
// The world he sees can lag a moment behind a torch he's just put up (he once put up two a block
// apart, using up his last ones): for a while after one, he doesn't put up another this close.
const RECENT = { blocks: 8, ms: 30_000 }
const WALL_REACH = 3 // how far to his left he looks for a wall
// Torches go into plain stone only: never into ore (he'd dig it out from under the torch, and it
// hides the ore), dirt or gravel.
const STONE = new Set(['stone', 'deepslate', 'granite', 'diorite', 'andesite', 'tuff', 'calcite',
  'dripstone_block', 'sandstone', 'red_sandstone', 'smooth_basalt', 'blackstone', 'basalt'])
let lastTorch = null // { at: Vec3, when }
let trail = null // where he was when his course was last worked out
let course = 0 // the way he's going (a yaw), from how he moves, not where he looks: digging
//                ore on a side wall he faces the wall, but "left" is left of the way in

function installTorches () {
  steve.bot.on('physicsTick', torchTick)
}

const torchTick = every(500, () => {
  const at = steve.bot.entity.position
  if (!trail || at.distanceTo(trail) > 5) trail = at.clone() // a new start (or a teleport)
  else if (at.distanceTo(trail) >= 1) {
    course = Math.atan2(-(at.x - trail.x), -(at.z - trail.z)) // mineflayer's yaw: north is 0, west is π/2
    trail = at.clone()
  }
  if (steve.hands || !steve.errand || !['cave', 'mine'].includes(steve.errand.how) || steve.fighting || steve.bot.targetDigBlock) return
  steve.hands = 'torch'
  lightTheWay().catch((err) => console.log('[body] torch failed:', err.message)).finally(() => { steve.hands = null })
})

// Dark where he stands: no daylight getting in, and no torch or lava close enough to light it up.
function inTheDark () {
  const head = steve.bot.entity.position.floored().offset(0, 1, 0)
  return !openToSky(head) && lightAt(head) < DARK
}

// The light at `pos` from the blocks around it that give light (torches, lava, glowstone, ...):
// each one's light, less one for every block between, as in the game (walls in the way aren't
// counted). Worked out here because the light the server sends him isn't kept up to date: next
// to a torch he'd put up half a minute before, it said pitch dark.
function lightAt (pos) {
  const glows = steve.bot.registry.blocksArray.filter((b) => b.emitLight > 0)
  if (!glows.length) return 0
  const emits = new Map(glows.map((b) => [b.name, b.emitLight]))
  let light = 0
  for (const p of steve.bot.findBlocks({ matching: glows.map((b) => b.id), point: pos, maxDistance: 15, count: 64 })) {
    const steps = Math.abs(p.x - pos.x) + Math.abs(p.y - pos.y) + Math.abs(p.z - pos.z)
    light = Math.max(light, (emits.get(steve.bot.blockAt(p)?.name) || 0) - steps)
  }
  return light
}

// The way he's facing, to the nearest compass point, and the side to his left: facing north
// (-z), left is west (-x).
function leftOf (yaw) {
  const dx = -Math.sin(yaw)
  const dz = -Math.cos(yaw)
  const [fx, fz] = Math.abs(dx) > Math.abs(dz) ? [Math.sign(dx), 0] : [0, Math.sign(dz)]
  return [fz, -fx || 0] // (not -0)
}

// Where a torch goes on the wall to his left: the first solid block to his left, up to WALL_REACH
// away (in a wide tunnel he walks down the middle), at head height or else just above it, and only
// if that block is stone. Null if there's no stone wall on his left there.
function leftWallSpot (feet, yaw) {
  const [lx, lz] = leftOf(yaw)
  for (const dy of [1, 2]) {
    for (let k = 1; k <= WALL_REACH; k++) {
      const cell = steve.bot.blockAt(feet.offset(lx * (k - 1), dy, lz * (k - 1)))
      if (!cell || cell.boundingBox !== 'empty' || cell.name === 'water') break // no room for a torch here
      const wall = steve.bot.blockAt(feet.offset(lx * k, dy, lz * k))
      if (wall && wall.boundingBox === 'block') {
        if (STONE.has(wall.name)) return { wall, face: new Vec3(-lx || 0, 0, -lz || 0) }
        break // the wall is here, but it's ore or dirt: not this height
      }
    }
  }
  return null
}

// He put a torch up this close only a moment ago (the light may not have reached him yet).
function justLit (at, now = Date.now()) {
  return Boolean(lastTorch) && now - lastTorch.when < RECENT.ms && at.distanceTo(lastTorch.at) <= RECENT.blocks
}

async function lightTheWay () {
  if (!inTheDark() || !have('torch') || justLit(steve.bot.entity.position)) return
  const spot = leftWallSpot(steve.bot.entity.position.floored(), course)
  if (!spot) return // open cave floor, no wall on his left: on to where there is one
  await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === 'torch'), 'hand')
  await steve.bot.placeBlock(spot.wall, spot.face)
  const at = spot.wall.position.plus(spot.face)
  noteTorch(at)
  markTorch(at) // his own: it doesn't keep him off the ore beside it
  console.log(`[body] torch on the left wall at ${at}`)
}

function noteTorch (at, when = Date.now()) {
  lastTorch = { at: at.offset(0.5, 0.5, 0.5), when }
}

module.exports = { inTheDark, installTorches, justLit, leftOf, leftWallSpot, lightAt, noteTorch }
