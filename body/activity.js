// What Steve is doing, one thing at a time. It decides where the pathfinder takes him.
//   idle                              standing still
//   following { username }            with a player, guarding them
//   showing { username, pos, until }  walked over to a find, waiting for the player; then following them
//   working                           on an errand (steve.errand), which steers him itself
// A fight (steve.fighting) interrupts any of these; resume() goes back to it afterwards.
//
// An errand winds down by itself: a player calling Steve back makes him follow them at once, and
// the errand notices it's been stopped, reports and ends (see commands.js and errands/index.js).

const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { playerEntity } = require('./players')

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

module.exports = { become, doing, doneShowing, doneWorking, resume, showingWhat, withWhom }
