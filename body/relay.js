// Passing on to the brain what happens in the world: chat, deaths and advancements, weather, nightfall.

const steve = require('./steve')
const { emit } = require('./link')
const { faceSpeaker } = require('./players')

function installRelay () {
  steve.bot.on('chat', (username, message) => {
    if (username === steve.bot.username) return
    faceSpeaker(username)
    emit({ type: 'chat', username, message })
  })
  steve.bot.on('whisper', (username, message) => {
    if (username !== steve.bot.username) emit({ type: 'whisper', username, message })
  })
  steve.bot.on('message', (msg) => relaySystemMessage(msg))
  steve.bot.on('rain', relayWeather)
  steve.bot.on('weatherUpdate', relayWeather)
  steve.bot.on('time', watchForDusk)
  steve.bot.on('playerJoined', (p) => {
    if (p.username !== steve.bot.username) emit({ type: 'player_joined', username: p.username })
  })
  steve.bot.on('playerLeft', (p) => emit({ type: 'player_left', username: p.username }))
}

// Deaths and advancements arrive as translated system messages: the key says what happened,
// the first argument is the player.
function relaySystemMessage (msg) {
  const key = msg.translate || ''
  const args = (msg.with || []).map((part) => part.toString())
  const username = args[0]
  if (!username) return
  if (key.startsWith('death.')) { // his own too: the brain tells everyone what got him
    emit({ type: 'death', username, text: msg.toString() })
  } else if (username === steve.bot.username) {
    // his own advancements aren't news
  } else if (key.startsWith('chat.type.advancement.')) {
    const title = (args[1] || '').replace(/^\[|\]$/g, '')
    emit({ type: 'advancement', username, title, kind: key.split('.').pop() })
  }
}

// Like Minecraft itself: a thunderstorm needs rain AND a thunder level near full. The thunder level
// alone drifts up and down on clear days too (that was the cause of false storm warnings).
function isThundering () {
  return steve.bot.isRaining && steve.bot.thunderState > 0.9
}

let lastWeather = null
let wasDay = null

// After a reconnect: the first reading is just how things are, not a change.
function forgetWeather () {
  lastWeather = null
  wasDay = null
}

function relayWeather () {
  const now = { raining: steve.bot.isRaining, thunder: isThundering() }
  if (lastWeather && now.raining === lastWeather.raining && now.thunder === lastWeather.thunder) return
  const first = lastWeather === null
  lastWeather = now
  if (!first) emit({ type: 'weather', ...now }) // the first reading is just how things were when Steve joined
}

// Sunset starts at 12000 ticks; monsters spawn from about 13000. One event per evening,
// and none when Steve joins at night.
const DUSK = 12000
const DAWN = 23000
function watchForDusk () {
  const t = steve.bot.time.timeOfDay
  const day = t < DUSK || t >= DAWN
  if (wasDay === true && !day) emit({ type: 'dusk', dimension: steve.bot.game.dimension })
  wasDay = day
}

// Daytime: before dusk or after dawn.
function isDay () {
  const t = steve.bot.time.timeOfDay
  return t < DUSK || t >= DAWN
}

function worldNow () {
  // ready: in the world, with the ground under him loaded (a brain that reconnects asks: the body may
  // have been in the world all along, and then it never says it spawned)
  const ready = Boolean(steve.bot.entity && steve.bot.blockAt(steve.bot.entity.position))
  // day: Minecraft days so far (a new one each sunrise, or when everyone sleeps): Steve's daily limits count these
  return { ok: true, message: 'ok', time: steve.bot.time.timeOfDay, day: steve.bot.time.day, raining: steve.bot.isRaining, thunder: isThundering(), dimension: steve.bot.game.dimension, ready }
}

module.exports = { forgetWeather, installRelay, isDay, worldNow }
