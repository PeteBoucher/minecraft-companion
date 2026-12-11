// Placing blocks (filling creeper craters; building, later). Only into empty space, so placing
// never overwrites anything.

const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { withTimeout } = require('../util')

// What a block may go into: empty space, water and lava, and plants that get flattened anyway.
const FREE = new Set(['air', 'cave_air', 'water', 'lava', 'short_grass', 'tall_grass', 'fern', 'large_fern', 'dead_bush',
  'snow', 'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet', 'red_tulip', 'orange_tulip', 'white_tulip',
  'pink_tulip', 'oxeye_daisy', 'cornflower', 'lily_of_the_valley', 'pink_petals', 'wildflowers', 'leaf_litter',
  'bush', 'short_dry_grass', 'tall_dry_grass', 'firefly_bush'])

function isFree (pos) {
  const b = steve.bot.blockAt(pos)
  return Boolean(b) && FREE.has(b.name)
}

// Walk to where he can place `item` into `cell`, and place it. False if there's nothing next to
// the cell to place it against (yet), or he couldn't get there.
async function placeBlockAt (cell, item) {
  const goal = new goals.GoalPlaceBlock(cell, steve.bot.world, { range: 4.5 })
  if (!goal.facesPos.length) return false
  try {
    await withTimeout(steve.bot.pathfinder.goto(goal), 20000)
    const at = goal.getFaceAndRef(steve.bot.entity.position.offset(0, 1.6, 0))
    if (!at) return false
    await steve.bot.equip(steve.bot.inventory.items().find((i) => i.name === item), 'hand')
    await steve.bot.placeBlock(steve.bot.blockAt(at.ref), at.face.scaled(-1))
    return true
  } catch (err) {
    if (!steve.fighting) console.log(`[body] couldn't place ${item} at ${cell}: ${err.message}`)
    return false
  }
}

module.exports = { FREE, isFree, placeBlockAt }
