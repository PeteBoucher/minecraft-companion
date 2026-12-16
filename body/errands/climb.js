// Climbing: a pillar to stand on, the way players do it (look down, jump, put a block under his feet at
// the top of the jump), and down again one block at a time, digging out the one he stands on, so
// nothing is left behind and he never falls more than a block. Scaffolding if he has enough, else dirt.
// Used for tall walls (the pillar he builds the rows above the second from) and, later, giant trees.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { isFree } = require('./place')
const { sleep, withTimeout } = require('../util')
const { have } = require('../world')

const CLIMB_BLOCKS = ['scaffolding', 'dirt'] // best first
const DANGER = /^(water|lava|fire|soul_fire|magma_block|powder_snow|cactus|sweet_berry_bush)$/

// What he'd climb on for a pillar this high: scaffolding if he has enough, else dirt (null: neither).
function climbBlock (height) {
  return CLIMB_BLOCKS.find((name) => have(name) >= height) || null
}

// Somewhere to build a pillar from: ground (solid, not dangerous) with room above it for him and the
// pillar, `height` blocks of it plus his own 2. -> the y his feet are at on the ground there, or null.
function pillarGround (x, z, fromY, toY, height) {
  for (let y = fromY; y >= toY; y--) {
    const ground = steve.bot.blockAt(new Vec3(x, y - 1, z))
    if (!ground || isFree(ground.position) || DANGER.test(ground.name)) continue
    let room = true
    for (let up = 0; up < height + 2 && room; up++) room = isFree(new Vec3(x, y + up, z)) && steve.bot.blockAt(new Vec3(x, y + up, z)).name !== 'water'
    return room ? y : null
  }
  return null
}

// Stand at `spot` (feet there) and pillar up `height` blocks of `item`. -> the cells of the pillar,
// bottom first (as far as he got; it throws if he couldn't get to the spot).
async function pillarUp (spot, height, item) {
  await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(spot.x, spot.y, spot.z)), 30000)
  steve.bot.pathfinder.setGoal(null)
  const placed = []
  for (let i = 0; i < height; i++) if (!await jumpAndPlace(item, placed)) break // stand on what there is
  return placed
}

// One block under his feet: jump, and at the top of the jump (clear of the block: the server refused
// it on the way up) put it in. A few tries. Where his feet really are, each time, and every block that
// goes in is added to `placed`, so whatever happens it's all taken down again (playtest: a block off
// where he was expected to be, three tries left three dirt floating that nobody knew about).
// -> true once he's stood on one.
async function jumpAndPlace (item, placed) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const feet = steve.bot.entity.position.floored()
    const below = steve.bot.blockAt(feet.offset(0, -1, 0))
    const stack = steve.bot.inventory.items().find((s) => s.name === item)
    if (!stack) return false
    await steve.bot.equip(stack, 'hand')
    await steve.bot.look(steve.bot.entity.yaw, -Math.PI / 2, true)
    steve.bot.setControlState('jump', true)
    try {
      for (let t = 0; t < 30 && steve.bot.entity.position.y < feet.y + 1.15; t++) await steve.bot.waitForTicks(1)
      // On scaffolding, clicking its side puts the new one on top of the column (clicking its top would
      // put it alongside); on anything else, the top.
      const face = below.name === 'scaffolding' ? new Vec3(1, 0, 0) : new Vec3(0, 1, 0)
      await steve.bot._genericPlace(below, face, { swingArm: 'right', forceLook: 'ignore' })
    } finally {
      steve.bot.setControlState('jump', false)
    }
    for (let t = 0; t < 30 && !steve.bot.entity.onGround; t++) await sleep(50)
    await sleep(150)
    if (steve.bot.blockAt(feet)?.name === item) {
      placed.push(feet)
      if (steve.bot.entity.position.floored().y > feet.y) return true
    }
  }
  return false
}

// Down a pillar: dig out the block under his feet, one at a time, top first, and catch each as he drops.
async function pillarDown (cells) {
  for (const cell of [...cells].reverse()) {
    const block = steve.bot.blockAt(cell)
    if (!block || isFree(cell)) continue
    await steve.bot.dig(block, true)
    for (let t = 0; t < 30 && !steve.bot.entity.onGround; t++) await sleep(50)
    await sleep(150) // the block he dug drops where he lands: he picks it up
  }
}

module.exports = { climbBlock, jumpAndPlace, pillarDown, pillarGround, pillarUp }
