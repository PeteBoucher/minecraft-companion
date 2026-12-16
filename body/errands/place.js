// Placing blocks (filling creeper craters; building, later). Only into empty space, so placing
// never overwrites anything.

const { goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')
const steve = require('../steve')
const { withTimeout } = require('../util')

// What a block may go into: empty space, water and lava, and plants that get flattened anyway.
const FREE = new Set(['air', 'cave_air', 'water', 'lava', 'short_grass', 'tall_grass', 'fern', 'large_fern', 'dead_bush',
  'snow', 'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet', 'red_tulip', 'orange_tulip', 'white_tulip',
  'pink_tulip', 'oxeye_daisy', 'cornflower', 'lily_of_the_valley', 'pink_petals', 'wildflowers', 'leaf_litter',
  'bush', 'short_dry_grass', 'tall_dry_grass', 'firefly_bush',
  // water plants are water to a builder (kelp at the surface ended a bridge early, as if it were the far bank)
  'kelp', 'kelp_plant', 'seagrass', 'tall_seagrass', 'bubble_column'])
const WATERY = new Set(['water', 'kelp', 'kelp_plant', 'seagrass', 'tall_seagrass', 'bubble_column'])
const KELP = new Set(['kelp', 'kelp_plant']) // not replaceable: broken (instantly) before a block goes there

function isFree (pos) {
  const b = steve.bot.blockAt(pos)
  return Boolean(b) && FREE.has(b.name)
}

// His body overlaps the cell (0.3 either side of where he stands, 1.8 tall): the server refuses a
// block there. The pathfinder counts him there once he's in the right block, not in its middle, and
// beside a wall he stood half in the next block (playtest: "the block is still air").
function overlaps (cell) {
  const p = steve.bot.entity.position
  return p.x + 0.3 > cell.x && p.x - 0.3 < cell.x + 1 && p.z + 0.3 > cell.z && p.z - 0.3 < cell.z + 1 &&
    p.y + 1.8 > cell.y && p.y < cell.y + 1
}

// Out of the cell's way: into the middle of the block he's in, or, standing in the cell itself, out of
// it to wherever he can still place it from. -> true once he's clear.
async function clearOf (cell, goal) {
  if (!overlaps(cell)) return true
  const feet = steve.bot.entity.position.floored()
  if (feet.x === cell.x && feet.z === cell.z) {
    if (!goal) return false
    try { await withTimeout(steve.bot.pathfinder.goto(goal), 10000) } catch (err) { return false }
    if (!overlaps(cell)) return true
  }
  const middle = steve.bot.entity.position.floored().offset(0.5, 0, 0.5)
  steve.bot.pathfinder.setGoal(null)
  await steve.bot.lookAt(middle.offset(0, 1.6, 0), true)
  steve.bot.setControlState('forward', true)
  try {
    for (let t = 0; t < 20 && overlaps(cell); t++) await new Promise((resolve) => setTimeout(resolve, 50))
  } finally {
    steve.bot.setControlState('forward', false)
  }
  return !overlaps(cell)
}

// Walk to where he can place `item` into `cell`, and place it. False if there's nothing next to
// the cell to place it against (yet), or he couldn't get there.
async function placeBlockAt (cell, item) {
  const goal = new goals.GoalPlaceBlock(cell, steve.bot.world, { range: 4.5 })
  if (!goal.facesPos.length) return false
  try {
    await withTimeout(steve.bot.pathfinder.goto(goal), 20000)
    if (!await clearOf(cell, goal)) return false
    const at = goal.getFaceAndRef(steve.bot.entity.position.offset(0, 1.6, 0))
    if (!at) return false
    const block = steve.bot.inventory.items().find((i) => i.name === item)
    if (!block) return false // the last one went a moment ago
    await steve.bot.equip(block, 'hand')
    await steve.bot.placeBlock(steve.bot.blockAt(at.ref), at.face.scaled(-1))
    return true
  } catch (err) {
    if (!steve.fighting) console.log(`[body] couldn't place ${item} at ${cell}: ${err.message}`)
    return false
  }
}

// Bridging, the sneak technique: stand on `ref` (the end of the bridge, or the bank), sneak, and
// place `item` into `cell` against ref's side. The pathfinder's place goal wants to see that face,
// and from on top of the block it can't: past the first block he stopped, "stuck". The server only
// checks reach. -> true if placed.
// (A walled bridge's sides and walls: standing on the middle of the slice, `stand`, against it or a side.)
async function placeFromAbove (ref, cell, item, stand = ref) {
  try {
    await withTimeout(steve.bot.pathfinder.goto(new goals.GoalBlock(stand.x, stand.y + 1, stand.z)), 20000)
    const there = steve.bot.blockAt(cell)
    if (there && KELP.has(there.name)) await steve.bot.dig(there, true)
    const block = steve.bot.inventory.items().find((i) => i.name === item)
    if (!block) return false
    await steve.bot.equip(block, 'hand')
    steve.bot.setControlState('sneak', true)
    await steve.bot.placeBlock(steve.bot.blockAt(ref), cell.minus(ref))
    return true
  } catch (err) {
    if (!steve.fighting) console.log(`[body] couldn't place ${item} at ${cell} from ${ref}: ${err.message}`)
    return false
  }
}

// On top of the block below `cell`, from where he stands (on a wall's top, the block he's on is
// beside it, and that top face is in plain view: just ahead of his feet, or level with them).
// Sneaking, so he can't walk off. -> true if placed.
async function placeOnTop (cell, item) {
  const below = steve.bot.blockAt(cell.offset(0, -1, 0))
  if (!below || FREE.has(below.name)) return false
  const block = steve.bot.inventory.items().find((i) => i.name === item)
  if (!block) return false
  try {
    steve.bot.setControlState('sneak', true)
    if (!await clearOf(cell)) return false
    await steve.bot.equip(block, 'hand')
    await steve.bot.placeBlock(below, new Vec3(0, 1, 0))
    return true
  } catch (err) {
    if (!steve.fighting) console.log(`[body] couldn't place ${item} at ${cell} on top of the row below: ${err.message}`)
    return !FREE.has(steve.bot.blockAt(cell)?.name) // it went in, the confirmation was just slow
  }
}

module.exports = { FREE, WATERY, isFree, overlaps, placeBlockAt, placeFromAbove, placeOnTop }
