// Sleeping, like a player: when the players go to bed (the brain notices and asks), Steve walks to
// the nearest free bed and sleeps too, which also makes it his respawn point (without one he
// respawned at the world spawn, thousands of blocks from home). Sleeping resets his phantom
// clock: never sleeping, he was hunted by phantoms every night.

const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { become, withWhom } = require('./activity')
const { withTimeout } = require('./util')

const BED_RADIUS = 32 // a spare bed "nearby"

// The free beds near him, nearest first.
function freeBeds () {
  const bot = steve.bot
  const ids = Object.values(bot.registry.blocksByName).filter((b) => b.name.endsWith('_bed')).map((b) => b.id)
  return bot.findBlocks({ matching: ids, maxDistance: BED_RADIUS, count: 32 })
    .map((pos) => bot.blockAt(pos))
    .filter((block) => block && !bot.parseBedMetadata(block).occupied)
}

// {cmd: "sleep"}: to the nearest free bed and into it. -> {ok, bed} or {ok: false, reason:
// busy | no_bed | far | monsters | not_night | error}. Awake again (morning, or told to get up), he
// goes back to whoever he was with.
async function goToBed () {
  const bot = steve.bot
  if (bot.isSleeping) return { ok: true, message: 'already asleep' }
  if (steve.errand || steve.fighting) return { ok: false, reason: 'busy', message: 'busy' }
  const beds = freeBeds()
  if (!beds.length) return { ok: false, reason: 'no_bed', message: 'there is no free bed nearby' }
  const buddy = withWhom()
  become('idle')
  const back = () => { if (buddy) become('following', { username: buddy }) }
  bot.once('wake', back)
  let why = null
  for (const bed of beds.slice(0, 3)) { // another player might take the nearest first
    const at = bed.position
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(at.x, at.y, at.z, 1)), 30000)
      await bot.sleep(bot.blockAt(at))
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
