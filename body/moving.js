// How Steve walks: the pathfinder's settings, and giving up when a walk fails or he's stuck.

const { Movements, goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { endFight, lostTheWay } = require('./activity')
const { couldNotReach } = require('./buddy')
const { woodenDoorIds } = require('./doors')
const { emit } = require('./link')
const { withTimeout } = require('./util')

function installMoving () {
  steve.bot.pathfinder.setMovements(makeMoves())
  steve.bot.on('physicsTick', watchForStuck)
  steve.bot.on('goal_reached', () => emit({ type: 'goal_reached' }))
  steve.bot.on('path_update', (r) => {
    if (r.status !== 'noPath' && r.status !== 'timeout') return
    if (steve.fighting) {
      couldNotReach(steve.fighting) // a skeleton up on a cliff: leave it, don't teleport away
      endFight()
      return
    }
    if (lostTheWay()) return
    steve.bot.pathfinder.setGoal(null)
    emit({ type: 'path_failed', reason: r.status })
  })
}

// Steve is a guest in our world: he never breaks or places blocks while walking. On an errand
// he only breaks the blocks he's gathering (see mayBreak); digging his way to them left
// gouges and drops all over a hillside.
const DROP = 6 // the pathfinder's measure: the solid block he lands on is up to this far below his feet
const STEP = 2 // ...one below where he stands: a 1-block step down, which he can step back up

// In a cave he only goes down steps he can climb back up: he once jumped down a ravine for iron,
// with no way back to the player but a teleport.
function onlyClimbable (on) {
  steve.bot.pathfinder.movements.maxDropDown = on ? STEP : DROP
}

// Building a bridge: no drops either, and keep out of the water (from there he can't place the
// next block, and he'd count as fallen in).
function bridging (on) {
  onlyClimbable(on)
  steve.bot.pathfinder.movements.liquidCost = on ? 100 : 1
}

function makeMoves () {
  const moves = new Movements(steve.bot)
  moves.canDig = false
  moves.scafoldingBlocks = [] // never places blocks to get somewhere
  moves.allow1by1towers = false
  moves.maxDropDown = DROP // enough to hop out of a tree; costs a little fall damage
  // mineflayer-pathfinder 2.4.5 can't path through doors: canOpenDoors only covers fence gates, and
  // a door's upper half counts as a wall to dig through. So plan as if wooden doors were open
  // (they count as walk-through, like carpets) and let openDoorsOnTheWay() open them for real.
  moves.canOpenDoors = true // still useful for fence gates
  for (const id of woodenDoorIds()) moves.carpets.add(id)
  return moves
}

// If Steve is meant to be walking but hasn't got anywhere for a while (stuck on a door, a
// fence corner, ...), give up and tell the brain, which teleports him to the player instead.
const STUCK_MS = 8000
let stuckCheck = null // { pos, since }
function watchForStuck () {
  if (!steve.bot.pathfinder.isMoving()) { stuckCheck = null; return }
  const now = Date.now()
  if (!stuckCheck || steve.bot.entity.position.distanceTo(stuckCheck.pos) > 1.5) {
    stuckCheck = { pos: steve.bot.entity.position.clone(), since: now }
  } else if (now - stuckCheck.since > STUCK_MS) {
    stuckCheck = null
    console.log('[body] stuck, giving up on this path')
    steve.bot.pathfinder.setGoal(null)
    if (steve.errand) return // the errand skips that block and tries another
    const wasFighting = Boolean(steve.fighting)
    if (wasFighting) endFight()
    if (lostTheWay() || wasFighting) return
    emit({ type: 'path_failed', reason: 'stuck' })
  }
}

// Walk to where he can reach this block (to dig it, or open a chest or crafting table). 4.5 is a
// player's reach; the pathfinder measures it from his feet, which is cautious already (4 left ore
// in the top of a tunnel wall out of reach: from the right spot it measured 4.1).
function walkWithinReach (pos) {
  return withTimeout(steve.bot.pathfinder.goto(new goals.GoalLookAtBlock(pos, steve.bot.world, { reach: 4.5 })), 30000)
}

module.exports = { bridging, installMoving, onlyClimbable, walkWithinReach }
