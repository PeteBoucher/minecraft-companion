// Our convention: in caves, torches go on the left wall going in. Coming out they're on your
// right, so they point the way home. Steve lights the way on a cave errand whenever it's dark
// where he is and there's no torch nearby, from the torches he carries.

const { Vec3 } = require('vec3')
const steve = require('../steve')
const { marks, markTorch } = require('../marks')
const { every } = require('../util')
const { blockIds, have } = require('../world')

const DARK = 8 // light below this (from the sky or from torches) is dark enough to light
const SPACING = 7 // he lights it only if no torch is this close already
const WALL_REACH = 3 // how far to his left he looks for a wall
// Torches go into plain stone only: never into ore (he'd dig it out from under the torch, and it
// hides the ore), dirt or gravel.
const STONE = new Set(['stone', 'deepslate', 'granite', 'diorite', 'andesite', 'tuff', 'calcite',
  'dripstone_block', 'sandstone', 'red_sandstone', 'smooth_basalt', 'blackstone', 'basalt'])
let placing = false
let trail = null // where he was when his heading was last worked out
let heading = 0 // the way he's going (a yaw), from how he moves, not where he looks: digging
//                 ore on a side wall he faces the wall, but "left" is left of the way in

function installTorches () {
  steve.bot.on('physicsTick', torchTick)
}

const torchTick = every(500, () => {
  const at = steve.bot.entity.position
  if (!trail || at.distanceTo(trail) > 5) trail = at.clone() // a new start (or a teleport)
  else if (at.distanceTo(trail) >= 1) {
    heading = Math.atan2(-(at.x - trail.x), -(at.z - trail.z)) // mineflayer's yaw: north is 0, west is π/2
    trail = at.clone()
  }
  if (placing || !steve.errand || steve.errand.how !== 'cave' || steve.fighting || steve.bot.targetDigBlock) return
  placing = true
  lightTheWay().catch((err) => console.log('[body] torch failed:', err.message)).finally(() => { placing = false })
})

// Dark where he stands: no daylight getting in, and no torch close enough to light it up.
function inTheDark () {
  const head = steve.bot.blockAt(steve.bot.entity.position.floored().offset(0, 1, 0))
  return Boolean(head) && head.skyLight < DARK && head.light < DARK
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

// One of his own torches this close, by his own record: the world he sees can lag a moment
// behind (he once put up two torches a block apart, using up his last ones).
function ownTorchNear (at) {
  for (const key of marks.torches) {
    const [x, y, z] = key.slice(1, -1).split(', ').map(Number)
    if (at.distanceTo(new Vec3(x + 0.5, y + 0.5, z + 0.5)) <= SPACING) return true
  }
  return false
}

async function lightTheWay () {
  if (!inTheDark() || !have('torch')) return
  const lit = steve.bot.findBlocks({ matching: blockIds(['torch', 'wall_torch']), maxDistance: SPACING, count: 1 })
  if (lit.length || ownTorchNear(steve.bot.entity.position)) return
  const spot = leftWallSpot(steve.bot.entity.position.floored(), heading)
  if (!spot) return // open cave floor, no wall on his left: on to where there is one
  await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === 'torch'), 'hand')
  await steve.bot.placeBlock(spot.wall, spot.face)
  const at = spot.wall.position.plus(spot.face)
  markTorch(at) // his own: it doesn't keep him off the ore beside it
  console.log(`[body] torch on the left wall at ${at}`)
}

module.exports = { inTheDark, installTorches, leftOf, leftWallSpot, ownTorchNear }
