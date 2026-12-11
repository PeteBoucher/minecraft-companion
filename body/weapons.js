// Keeping his best weapon in hand.

const steve = require('./steve')

// Best first. Steve keeps his best weapon in hand, so he's ready when a fight starts: the sword
// he earned, or a better one a player gave him.
const WEAPONS = ['netherite_sword', 'diamond_sword', 'iron_sword', 'copper_sword', 'stone_sword', 'golden_sword',
  'wooden_sword', 'netherite_axe', 'diamond_axe', 'iron_axe', 'copper_axe', 'stone_axe', 'golden_axe', 'wooden_axe',
  'mace', 'trident']

function weaponTick () {
  const now = Date.now()
  if (now - lastWeaponCheck > 2000) { lastWeaponCheck = now; holdBestWeapon() }
}

const rank = (item) => (item ? WEAPONS.indexOf(item.name) : -1)
let equipping = false
let lastWeaponCheck = 0
function holdBestWeapon () {
  if (equipping || (steve.errand && !steve.fighting)) return // on an errand he holds the right tool, unless he's fighting
  let best = null
  for (const item of steve.bot.inventory.items()) {
    if (rank(item) !== -1 && (!best || rank(item) < rank(best))) best = item
  }
  const held = steve.bot.heldItem
  if (!best || (rank(held) !== -1 && rank(held) <= rank(best))) return
  equipping = true
  steve.bot.equip(best, 'hand')
    .then(() => console.log(`[body] holding ${best.name}`))
    .catch((err) => console.log('[body] equip failed:', err.message))
    .finally(() => { equipping = false })
}

module.exports = { holdBestWeapon, weaponTick }
