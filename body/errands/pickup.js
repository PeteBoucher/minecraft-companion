// Picking up what he breaks.

const { goals } = require('mineflayer-pathfinder')
const steve = require('../steve')
const { waitOutFight } = require('../activity')
const { sleep, withTimeout } = require('../util')

// Walk over every dropped item near `pos` to pick it up. A fight in between doesn't make him
// give up on them (it did: a zombie left a whole tree's logs lying on the ground).
const unreachableDrops = new Set() // item entity ids he couldn't get to; cleared for each errand
async function collectAround (pos, radius) {
  await sleep(500)
  const tried = unreachableDrops
  for (let i = 0; i < 16; i++) {
    await waitOutFight()
    const drop = Object.values(steve.bot.entities).find((en) => en.name === 'item' && !tried.has(en.id) &&
      en.position.distanceTo(pos) < radius && en.position.distanceTo(steve.bot.entity.position) > 1)
    if (!drop) return
    try {
      await walkOver(drop)
    } catch (err) {
      if (!steve.fighting) tried.add(drop.id) // out of reach: try the others
    }
  }
}

// Walk over a dropped item. One lying in a hole in a wall (where he dug ore out) has nowhere to
// stand on it, but he doesn't need to: like any player he picks up items within about a block of
// him (half a block above his head), so he walks up against the wall in front of the hole and
// it comes to him. No digging out a way in (that would leave a mess in the wall).
async function walkOver (drop) {
  const at = drop.position
  try {
    await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(at.x, at.y, at.z, 1)), 5000)
  } catch (err) {
    if (steve.fighting) throw err
    await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(at.x, at.y, at.z, 2)), 5000)
    if (at.y < steve.bot.entity.position.y - 0.5) throw err // below him: stepping out could walk him off a ledge
    await walkUpAgainst(drop)
    if (steve.bot.entities[drop.id]) throw err
  }
}

async function walkUpAgainst (drop) {
  await steve.bot.lookAt(drop.position, true)
  steve.bot.setControlState('forward', true)
  try {
    for (let i = 0; i < 10 && steve.bot.entities[drop.id]; i++) await sleep(100)
  } finally {
    steve.bot.setControlState('forward', false)
  }
}

function dropsNear (radius) {
  return Object.values(steve.bot.entities).some((en) => en.name === 'item' && !unreachableDrops.has(en.id) &&
    en.position.distanceTo(steve.bot.entity.position) < radius)
}

async function pickUpDrops (pos) {
  await sleep(300) // the drop appears a moment after the block breaks
  const centre = pos.offset(0.5, 0.5, 0.5)
  const drops = Object.values(steve.bot.entities).filter((en) => en.name === 'item' && en.position.distanceTo(centre) < 4)
  for (const drop of drops) {
    if (!steve.bot.entities[drop.id]) continue // already picked up on the way to another
    try {
      await walkOver(drop)
    } catch (err) { /* it fell somewhere he can't get to: leave it */ }
  }
}

module.exports = { collectAround, dropsNear, pickUpDrops, unreachableDrops }
