// Gestures: body language while the brain thinks and talks.

const steve = require('./steve')
const { resume } = require('./activity')
const { faceSpeaker } = require('./players')
const { sleep } = require('./util')

// Compass words (from the brain's notes) as (dx, dz); north is -Z, east is +X.
const DIRECTIONS = {
  north: [0, -1], 'north-east': [1, -1], east: [1, 0], 'south-east': [1, 1],
  south: [0, 1], 'south-west': [-1, 1], west: [-1, 0], 'north-west': [-1, -1]
}

let gesturing = false

function startGesture (msg) {
  gesture(msg).catch((err) => console.log('[body] gesture failed:', err.message))
  return { ok: true, message: `gesture ${msg.kind}` }
}

async function crouch (times, ms) {
  for (let i = 0; i < times; i++) {
    steve.bot.setControlState('sneak', true)
    await sleep(ms)
    steve.bot.setControlState('sneak', false)
    await sleep(ms)
  }
}

// nod: two quick crouches, "got it". wave: two arm swings at the player. point: turn toward a
// compass direction, swing the arm, then look back at the player. celebrate: a few hops with
// crouches in between. Never mid-fight, and one at a time; when he's walking, the pathfinder
// decides where he looks.
async function gesture (msg) {
  if (steve.fighting || gesturing) {
    console.log(`[body] skipped ${msg.kind} gesture (${steve.fighting ? 'fighting' : 'busy'})`)
    return
  }
  gesturing = true
  try {
    if (msg.kind === 'nod') {
      await crouch(2, 150)
    } else if (msg.kind === 'wave') {
      if (msg.username) faceSpeaker(msg.username)
      for (let i = 0; i < 2; i++) {
        steve.bot.swingArm('right')
        await sleep(350)
      }
    } else if (msg.kind === 'point' && DIRECTIONS[msg.direction]) {
      // Stop walking for a moment (the pathfinder would steer his head back to the path) and
      // snap round, like a player flicking the mouse, so the point is easy to see.
      const [dx, dz] = DIRECTIONS[msg.direction]
      steve.bot.pathfinder.setGoal(null)
      console.log(`[body] pointing ${msg.direction}`)
      await steve.bot.look(Math.atan2(-dx, -dz), 0.2, true)
      for (let i = 0; i < 2; i++) {
        steve.bot.swingArm('right')
        await sleep(400)
      }
      await sleep(1200)
      if (msg.username) faceSpeaker(msg.username)
      await sleep(300)
      resume()
    } else if (msg.kind === 'celebrate' && !steve.swimming) {
      for (let i = 0; i < 3; i++) {
        steve.bot.setControlState('jump', true)
        await sleep(300)
        steve.bot.setControlState('jump', false)
        await crouch(1, 120)
      }
    }
  } finally {
    steve.bot.setControlState('sneak', false)
    gesturing = false
  }
}

module.exports = { startGesture }
