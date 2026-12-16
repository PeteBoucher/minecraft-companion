// The companion's body: a mineflayer bot that relays game events to the Python brain and
// performs the actions it sends back. No decisions are made here.
//
// This file connects Steve to the server and wires up the parts of his body:
//   link.js         the link to the brain        commands.js    what the brain can ask (the protocol)
//   steve.js        his shared state             activity.js    what he's doing; where he heads
//   relay.js        chat, deaths, weather, dusk  players.js     finding the players he's with
//   moving.js       walking, getting stuck       doors.js       doors and gates
//   buddy.js        following, guarding, fights  survival.js    swimming, backing off when hurt
//   weapons.js      his best weapon in hand      gestures.js    body language
//   archaeology.js  suspicious sand and gravel   scout.js       finding things for the brain
//   world.js        block and inventory checks   util.js        timeouts, sleeping, throttling
//   errands/        gathering, chests, crafting

const fs = require('fs')
const path = require('path')
const mineflayer = require('mineflayer')
const { pathfinder } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { resume } = require('./activity')
const { installArchaeology } = require('./archaeology')
const { installBuddy } = require('./buddy')
const { handle } = require('./commands')
const { installDoors } = require('./doors')
const { installCraters } = require('./errands/craters')
const { finishErrand } = require('./errands/index')
const { installTorches } = require('./errands/torches')
const { emit, serve } = require('./link')
const { loadMarks } = require('./marks')
const { installMoving } = require('./moving')
const { forgetWeather, installRelay } = require('./relay')
const { installSurvival } = require('./survival')

loadMarks()

const cfg = {
  host: process.env.MC_HOST || 'localhost',
  port: Number(process.env.MC_PORT || 25565),
  version: process.env.MC_VERSION || '26.1',
  username: process.env.BOT_NAME || 'Steve',
  linkHost: process.env.BODY_HOST || '127.0.0.1',
  linkPort: Number(process.env.BODY_PORT || 7790),
}

// Everything the body prints also goes to logs/body.log (next to the brain's log), with a time.
const LOG_FILE = path.join(__dirname, '..', 'logs', 'body.log')
fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true })
const print = console.log
console.log = (...args) => {
  print(...args)
  const line = args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a))).join(' ')
  const now = new Date()
  const stamp = `${now.toLocaleString('sv-SE')},${String(now.getMilliseconds()).padStart(3, '0')}` // like the brain log
  fs.appendFile(LOG_FILE, `${stamp} ${line}\n`, () => {})
}

function startBot () {
  steve.bot = mineflayer.createBot({
    host: cfg.host,
    port: cfg.port,
    version: cfg.version,
    username: cfg.username,
    auth: 'offline',
  })

  steve.bot.loadPlugin(pathfinder)

  let installed = false // the first spawn wires everything up; later ones are respawns
  steve.bot.on('spawn', () => {
    if (installed) {
      // Back from dying: the old fight is over and the follow goal points at stale entities.
      steve.fighting = null
      steve.retreating = false
      if (steve.errand) finishErrand('died')
      resume()
      emit({ type: 'spawn', username: steve.bot.username, respawn: true })
      return
    }
    installed = true
    installDoors()
    installMoving()
    installBuddy()
    installSurvival()
    installArchaeology()
    installTorches()
    installCraters()
    console.log(`[body] spawned as ${steve.bot.username}`)
    emit({ type: 'spawn', username: steve.bot.username })
  })
  installRelay()
  steve.bot.on('kicked', (reason) => console.log('[body] kicked:', JSON.stringify(reason)))
  steve.bot.on('error', (err) => console.log('[body] error:', err.message))
  steve.bot.on('end', (reason) => {
    steve.bot = null
    forgetWeather()
    if (steve.away) {
      console.log('[body] logged off: nobody to play with')
      emit({ type: 'disconnected', reason: 'left' })
      return
    }
    console.log(`[body] disconnected (${reason}); reconnecting in 10s`)
    emit({ type: 'disconnected', reason: String(reason) })
    reconnecting = setTimeout(() => { reconnecting = null; startBot() }, 10_000)
  })
}

// Everyone left a while ago (the brain decides): he logs off like a player, rather than standing
// about alone all night. Back on when someone joins.
let reconnecting = null
steve.leave = () => {
  if (steve.away) return false
  steve.away = true
  if (reconnecting) { clearTimeout(reconnecting); reconnecting = null }
  if (steve.bot) steve.bot.quit('nobody to play with')
  return true
}
steve.join = () => {
  if (!steve.away) return false
  steve.away = false
  if (!steve.bot && !reconnecting) startBot()
  return true
}

serve(cfg.linkPort, cfg.linkHost, handle, () => {
  console.log(`[body] link listening on ${cfg.linkHost}:${cfg.linkPort}`)
  startBot()
})
