// Gathering blocks from the surface or a cliff face, without leaving pits.

const steve = require('../steve')
const { marks } = require('../marks')
const { mayBreak } = require('./protect')
const { blockIds, exposed, openToSky, wet } = require('../world')

const ERRAND_RADIUS = 48 // how far from where he is Steve looks for the next block
const CAVE_DEPTH = 24 // ore in caves: no deeper than this below where he set off

// Steve never digs holes he can't walk out of, and never digs into the ground.
//   surface: only the top layer, one block deep: open sky (or plants) above, and never the block
//            under one he just dug.
//   face:    only the outside of a cliff or hill: the air in front of it is open to the sky
//            (not a crevice or cave), it's no lower than where he started, and it was open before
//            he got there (so he never tunnels in).
//   cave:    ore he can see: open to air on some side (a cave wall, a cliff, a ravine), never more
//            than CAVE_DEPTH below where he set off. The air must have been there before he came:
//            ore uncovered by ore he dug, on this errand or an earlier one, doesn't count (following a vein down, he dug himself 18
//            blocks into a shaft he couldn't climb out of). He walks there (he never digs his
//            way), so ore he can't reach is skipped.
const SIDES = [[1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]]
function diggable (pos, e) {
  if (e.how === 'cave') return pos.y >= e.startY - CAVE_DEPTH && exposed(pos, marks.dug)
  if (e.how === 'face') {
    if (pos.y < e.startY) return false
    return SIDES.some(([dx, dy, dz]) => {
      const front = pos.offset(dx, dy, dz)
      return !e.dug.has(front.toString()) && openToSky(front)
    })
  }
  const above = steve.bot.blockAt(pos.offset(0, 1, 0))
  return Boolean(above) && above.boundingBox === 'empty' && !e.dug.has(above.position.toString())
}

// The nearest block he may dig, on dry land if there's any; underwater only when there isn't.
function nextTarget (e, skip) {
  // Checked during the search, not after it: the nearest few hundred dirt blocks are mostly
  // buried, and filtering those afterwards left nothing ("none left" in a field of grass).
  const ids = blockIds(e.targets)
  const ok = steve.bot.findBlocks({
    matching: ids, // block types first (quick: whole sections without any are skipped)...
    useExtraInfo: (block) => !skip.has(block.position.toString()) && diggable(block.position, e) && mayBreak(block),
    maxDistance: ERRAND_RADIUS,
    count: 32
  })
  return ok.find((pos) => !wet(pos)) || ok[0]
}

// The right tool for this block if he has one (a shovel for sand, a pickaxe for stone), else
// his bare hand: never a random block or sugar cane, which is no faster and looks silly.
async function holdToolFor (block) {
  const tool = steve.bot.pathfinder.bestHarvestTool(block)
  const bare = block.digTime(null, false, false, false, [], steve.bot.entity.effects)
  const quicker = tool && block.digTime(tool.type, false, false, false, [], steve.bot.entity.effects) < bare
  if (quicker) return steve.bot.equip(tool, 'hand')
  if (steve.bot.heldItem) return steve.bot.unequip('hand')
}

// Why there's nothing to dig: the blocks in range and what ruled each out, for the log.
function whyNone (e) {
  const found = steve.bot.findBlocks({ matching: blockIds(e.targets), maxDistance: ERRAND_RADIUS, count: 500 })
  const why = {}
  for (const pos of found) {
    const block = steve.bot.blockAt(pos)
    const reason = !diggable(pos, e) ? (e.how === 'cave' && pos.y < e.startY - CAVE_DEPTH ? 'too deep' : 'not open')
      : !mayBreak(block) ? 'protected' : 'skipped (no path or failed)'
    why[reason] = (why[reason] || 0) + 1
  }
  return `${found.length} in range` + Object.entries(why).map(([r, n]) => `, ${n} ${r}`).join('')
}

module.exports = { ERRAND_RADIUS, diggable, holdToolFor, nextTarget, whyNone }
