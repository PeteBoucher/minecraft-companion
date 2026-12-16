// Climbing: a pillar to stand on, the way players do it (look down, jump, put a block under his feet at
// the top of the jump), and down again one block at a time, digging out the one he stands on, so
// nothing is left behind and he never falls more than a block. Scaffolding if he has enough, else
// dirt, stone, gravel or logs, whatever he carries enough of. Used for tall walls (the pillar he builds
// the rows above the second from) and giant trees.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { isFree } = require('./place')
const { holdToolFor } = require('./blocks')
const { collectAround } = require('./pickup')
const { sleep, withTimeout } = require('../util')
const { have } = require('../world')

// Best first. Scaffolding comes down in one go (see pillarDown); the rest are what players carry plenty
// of in most places (logs, stone and gravel as well as dirt).
const CLIMB_BLOCKS = ['scaffolding', 'dirt', 'cobblestone', 'cobbled_deepslate', 'stone', 'gravel', 'sand']
const isLog = (name) => /_(log|stem)$/.test(name) && !name.startsWith('stripped_')
const DANGER = /^(water|lava|fire|soul_fire|magma_block|powder_snow|cactus|sweet_berry_bush)$/

// What he'd climb on for a pillar this high: the first of CLIMB_BLOCKS he has enough of, else a kind
// of log he has enough of (null: none). Never `except`: what he's building with, or the wood he's
// felling (it would come and go from the count).
function climbBlock (height, except = null) {
  const named = CLIMB_BLOCKS.find((name) => name !== except && have(name) >= height)
  if (named) return named
  const logs = [...new Set(steve.bot.inventory.items().map((i) => i.name))].filter((n) => isLog(n) && n !== except)
  return logs.find((name) => have(name) >= height) || null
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

// Down a pillar: dig out the block under his feet, one at a time, top first, with the tool that digs
// it quickest, and catch each as he drops. A scaffolding pillar from the ground he climbs down instead,
// and breaks at the bottom, and the whole of it comes down at once.
async function pillarDown (cells) {
  if (await scaffoldingDown(cells)) return
  for (const cell of [...cells].reverse()) {
    const block = steve.bot.blockAt(cell)
    if (!block || isFree(cell)) continue
    await holdToolFor(block)
    await steve.bot.dig(block, true)
    for (let t = 0; t < 30 && !steve.bot.entity.onGround; t++) await sleep(50)
    await sleep(150) // the block he dug drops where he lands: he picks it up
  }
}

// All of it scaffolding, from the bottom up to his feet: sneaking, he climbs down through it; at the
// bottom he breaks the lowest, and the rest falls and breaks too. -> true if it's all gone (false: dig
// it the ordinary way, whatever is left).
async function scaffoldingDown (cells) {
  if (cells.length < 2 || !cells.every((c) => steve.bot.blockAt(c)?.name === 'scaffolding')) return false
  const bottom = cells[0]
  steve.bot.setControlState('sneak', true)
  try {
    for (let t = 0; t < 100 && steve.bot.entity.position.y > bottom.y + 0.1; t++) await sleep(100)
  } finally {
    steve.bot.setControlState('sneak', false)
  }
  if (steve.bot.entity.position.y > bottom.y + 0.1) return false // didn't get down: block by block, then
  try {
    await steve.bot.dig(steve.bot.blockAt(bottom), true)
  } catch (err) {
    return false
  }
  for (let t = 0; t < 30 && cells.some((c) => steve.bot.blockAt(c)?.name === 'scaffolding'); t++) await sleep(100)
  await collectAround(bottom, 4)
  return cells.every((c) => steve.bot.blockAt(c)?.name !== 'scaffolding')
}

module.exports = { climbBlock, jumpAndPlace, pillarDown, pillarGround, pillarUp }
