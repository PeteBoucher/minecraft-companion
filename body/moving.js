// How Steve walks: the pathfinder's settings, and giving up when a walk fails or he's stuck.

const { Movements } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { doneShowing, resume, showingWhat } = require('./activity')
const { unreachable } = require('./buddy')
const { woodenDoorIds } = require('./doors')
const { emit } = require('./link')

// Steve is a guest in our world: he never breaks or places blocks while walking. On an errand
// he only breaks the blocks he's gathering (see mayBreak); digging his way to them left
// gouges and drops all over a hillside.
function installMoving () {
  steve.bot.pathfinder.setMovements(makeMoves())
  steve.bot.on('physicsTick', watchForStuck)
  steve.bot.on('goal_reached', () => emit({ type: 'goal_reached' }))
  steve.bot.on('path_update', (r) => {
    if (r.status !== 'noPath' && r.status !== 'timeout') return
    if (steve.fighting) {
      unreachable.set(steve.fighting.id, Date.now()) // a skeleton up on a cliff: leave it, don't teleport away
      steve.fighting = null
      resume()
      return
    }
    if (showingWhat()) {
      doneShowing()
      return
    }
    if (!steve.errand) {
      steve.bot.pathfinder.setGoal(null)
      emit({ type: 'path_failed', reason: r.status })
    }
  })
}

function makeMoves () {
  const moves = new Movements(steve.bot)
  moves.canDig = false
  moves.scafoldingBlocks = [] // never places blocks to get somewhere
  moves.allow1by1towers = false
  moves.maxDropDown = 6 // enough to hop out of a tree; costs a little fall damage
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
    if (steve.fighting || showingWhat()) {
      steve.fighting = null
      if (showingWhat()) doneShowing()
      else resume()
      return
    }
    emit({ type: 'path_failed', reason: 'stuck' })
  }
}

module.exports = { installMoving }
