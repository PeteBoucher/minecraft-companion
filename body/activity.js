// What Steve is doing, one thing at a time. It decides where the pathfinder takes him.
//   idle                              standing still
//   following { username }            with a player, guarding them
//   showing { username, pos, until }  walked over to a find, waiting for the player; then following them
//   working                           on an errand (steve.errand), which steers him itself
// A fight (steve.fighting) interrupts any of these; endFight() goes back to it afterwards. So
// the rest of the body never has to check each activity: it asks this module what to do.
//
// An errand winds down by itself: a player calling Steve back makes him follow them at once, and
// the errand notices it's been stopped, reports and ends (see commands.js and errands/index.js).

const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { playerEntity } = require('./players')
const { sleep } = require('./util')

const IDLE = { kind: 'idle' }
let current = IDLE

function doing (kind) {
  return current.kind === kind
}

// The player he's with (following, or showing something to), if any.
function withWhom () {
  return current.username || null
}

function showingWhat () {
  return doing('showing') ? current : null
}

// Start doing something else: any fight is dropped and he heads off.
function become (kind, details = {}) {
  current = kind === 'idle' ? IDLE : { kind, ...details }
  steve.fighting = null
  resume()
}

// Done showing (the player came, he waited long enough, or he can't get there): back to following them.
function doneShowing () {
  if (doing('showing')) become('following', { username: current.username })
}

// An errand ended. If nobody called him away meanwhile, he stands still.
function doneWorking () {
  if (doing('working')) current = IDLE
  resume()
}

// The fight is over (won, given up, too far, hurt): back to what he was doing.
function endFight () {
  steve.fighting = null
  resume()
}

// An errand pauses while he fights.
async function waitOutFight () {
  while (steve.fighting && steve.errand) await sleep(250)
}

// Showing ends when the player gets there, or he's waited long enough. Meanwhile he looks at the find.
function watchShowing (now) {
  if (!doing('showing')) return
  const buddy = playerEntity(current.username)
  const arrived = buddy.entity && buddy.entity.position.distanceTo(current.pos) < 4
  if (arrived || now > current.until) return doneShowing()
  if (!steve.bot.pathfinder.isMoving()) steve.bot.lookAt(current.pos.offset(0.5, 0.5, 0.5)).catch(() => {})
}

// He can't get where he was going. True if what he's doing deals with that itself; false means
// the brain should hear about it (it teleports him to the player).
function lostTheWay () {
  if (doing('showing')) { doneShowing(); return true }
  return Boolean(steve.errand) // the errand skips that block and tries another
}

// Point the pathfinder at what he's doing: after a fight, a door, an errand.
function resume () {
  const bot = steve.bot
  if (doing('showing')) {
    bot.pathfinder.setGoal(new goals.GoalNear(current.pos.x, current.pos.y, current.pos.z, 2))
    return
  }
  const buddy = doing('following') && playerEntity(current.username)
  if (buddy && buddy.entity) bot.pathfinder.setGoal(new goals.GoalFollow(buddy.entity, 2), true)
  else bot.pathfinder.setGoal(null)
}

module.exports = { become, doing, doneShowing, doneWorking, endFight, lostTheWay, resume, waitOutFight, watchShowing, withWhom }
