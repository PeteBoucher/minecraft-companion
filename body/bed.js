// Sleeping, like a player: when the players go to bed (the brain notices and asks), Steve walks to
// the nearest free bed and sleeps too, which also makes it his respawn point (without one he
// respawned at the world spawn, thousands of blocks from home). Sleeping resets his phantom
// clock: never sleeping, he was hunted by phantoms every night.

const fs = require('fs')
const path = require('path')
const { goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')
const steve = require('./steve')
const { become, withWhom } = require('./activity')
const { withTimeout } = require('./util')

const BED_RADIUS = 32 // a spare bed "nearby"
const BED_MAX_MS = 50000 // all of going to bed: the brain waits 60 s for the answer
const BED_FILE = path.join(__dirname, '..', 'data', 'bed.json') // the bed he last slept in: his respawn point

let going = false // on his way to bed: a second "sleep" mustn't start another walk

function respawnBed () {
  try {
    const [x, y, z] = JSON.parse(fs.readFileSync(BED_FILE, 'utf8')).bed
    return new Vec3(x, y, z)
  } catch (err) { return null }
}

function rememberBed (at) {
  try {
    fs.mkdirSync(path.dirname(BED_FILE), { recursive: true })
    fs.writeFileSync(BED_FILE, JSON.stringify({ bed: [at.x, at.y, at.z] }))
  } catch (err) { console.log('[body] could not save his bed:', err.message) }
}

// The free beds near him: his own (the one he respawns at) first if it's in range, then nearest first.
function freeBeds () {
  const bot = steve.bot
  const ids = Object.values(bot.registry.blocksByName).filter((b) => b.name.endsWith('_bed')).map((b) => b.id)
  const free = bot.findBlocks({ matching: ids, maxDistance: BED_RADIUS, count: 32 })
    .map((pos) => bot.blockAt(pos))
    .filter((block) => block && !bot.parseBedMetadata(block).occupied)
  const own = respawnBed()
  const isOwn = (b) => own && (b.position.equals(own) || b.position.distanceTo(own) <= 1) // either half
  return [...free.filter(isOwn), ...free.filter((b) => !isOwn(b))]
}

// {cmd: "sleep"}: to his own bed if it is near, else the nearest free one, and into it. -> {ok, bed} or {ok: false, reason:
// busy | no_bed | far | monsters | not_night | error}. Awake again (morning, or told to get up), he
// goes back to whoever he was with.
async function goToBed () {
  const bot = steve.bot
  if (bot.isSleeping) return { ok: true, message: 'already asleep' }
  if (steve.errand || steve.fighting || going) return { ok: false, reason: 'busy', message: 'busy' }
  going = true
  try {
    return await toBed()
  } finally {
    going = false
  }
}

async function toBed () {
  const bot = steve.bot
  const beds = freeBeds()
  if (!beds.length) return { ok: false, reason: 'no_bed', message: 'there is no free bed nearby' }
  const buddy = withWhom()
  become('idle')
  const back = () => { if (buddy) become('following', { username: buddy }) }
  bot.once('wake', back)
  let why = null
  const until = Date.now() + BED_MAX_MS
  for (const bed of beds.slice(0, 3)) { // another player might take the nearest first
    const at = bed.position
    const left = until - Date.now()
    if (left < 3000) { why = why || 'too far'; break }
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(at.x, at.y, at.z, 1)), Math.min(30000, left))
      await bot.sleep(bot.blockAt(at))
      rememberBed(at)
      console.log(`[body] asleep in the ${bed.name.replace(/_/g, ' ')} at (${at.x}, ${at.y}, ${at.z})`)
      return { ok: true, message: 'asleep', bed: [at.x, at.y, at.z] }
    } catch (err) {
      why = err.message
      console.log(`[body] couldn't sleep in the bed at (${at.x}, ${at.y}, ${at.z}): ${why}`)
      if (/monsters/.test(why) || /not night/.test(why)) break
    }
  }
  bot.removeListener('wake', back)
  back()
  const reason = /monsters/.test(why) ? 'monsters' : /not night/.test(why) ? 'not_night' : /timeout|too far/.test(why) ? 'far' : 'error'
  return { ok: false, reason, message: `couldn't sleep: ${why}` }
}

// {cmd: "wake"}: the players got up before morning, so he does too.
async function getUp () {
  if (!steve.bot.isSleeping) return { ok: true, message: 'already awake' }
  await steve.bot.wake()
  return { ok: true, message: 'got up' }
}

module.exports = { getUp, goToBed }
