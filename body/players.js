// Finding the players Steve is with.

const steve = require('./steve')

// Turn to look at whoever just talked to Steve, like a person would. Not mid-fight (he'd stop
// aiming at the mob), and only when they're close enough to see it. While walking, the pathfinder
// turns him back toward where he's going.
const FACE_RANGE = 32
function faceSpeaker (username) {
  if (steve.fighting) return
  const speaker = playerEntity(username)
  if (!speaker.entity || speaker.entity.position.distanceTo(steve.bot.entity.position) > FACE_RANGE) return
  steve.bot.lookAt(speaker.entity.position.offset(0, 1.62, 0)).catch(() => {})
}

function playerEntity (username) {
  const name = String(username).toLowerCase()
  const player = Object.values(steve.bot.players).find((p) => p.username.toLowerCase() === name)
  if (!player) return { error: `${username} is not online` }
  if (!player.entity) return { error: `${player.username} is too far away to see` }
  return { entity: player.entity, username: player.username }
}

function nearestPlayerTo (pos, range) {
  let best = null
  for (const p of Object.values(steve.bot.players)) {
    if (p.username === steve.bot.username || !p.entity) continue
    const d = p.entity.position.distanceTo(pos)
    if (d <= range && (!best || d < best.d)) best = { username: p.username, d }
  }
  return best
}

// The player a command is about, or the reason Steve can't see them.
function withPlayer (msg, then) {
  const target = playerEntity(msg.username)
  if (target.error) return { ok: false, message: target.error }
  return then(target)
}

module.exports = { faceSpeaker, nearestPlayerTo, playerEntity, withPlayer }
