// Our convention: creeper craters get filled. When a creeper blows up near Steve, he picks up
// what it dropped and fills the hole with dirt from his inventory, bottom up, back to the ground
// as it was before the blast (it greens over from the grass next to it). Then he goes back to
// what he was doing. Only holes open to the sky and away from anything built: a hole in a house
// wall is for its owner to mend, and a crater down a cave is the cave's.

const { Vec3 } = require('vec3')
const steve = require('../steve')
const { become, doing, withWhom } = require('../activity')
const { isDefending } = require('../buddy')
const { finishErrand } = require('./index')
const { collectAround } = require('./pickup')
const { FREE, placeBlockAt } = require('./place')
const { isGround, keepProtectionFresh, nearBuilt } = require('./protect')
const { emit } = require('../link')
const { every, sleep } = require('../util')
const { have, openToSky } = require('../world')

const HEAR = 32 // explosions further from him than this are someone else's business
const CREEPER_NEAR = 3 // a creeper this close to the blast set it off (not a player's TNT)
const PICKUP = 6 // how far around the blast he picks up what it dropped
const MAX_CELLS = 120 // more is not a creeper's crater
const REMEMBER_MS = 20 * 60 * 1000 // a crater he couldn't fill yet (no dirt, busy) waits this long
const DIRT = 'dirt'

const BEFORE = 5 // how far around the blast he notes the ground as it was (a creeper's blast is 3)
const craters = [] // { center: Vec3, at, before: [Vec3] (ground there before the blast), needsDirt }

function installCraters () {
  steve.bot._client.on('explosion', heardExplosion)
  steve.bot.on('physicsTick', craterTick)
}

function heardExplosion (packet) {
  const c = packet.center
  if (!c || !packet.blockCount) return // nothing was broken
  const center = new Vec3(c.x, c.y, c.z)
  if (center.distanceTo(steve.bot.entity.position) > HEAR) return
  const creeper = Object.values(steve.bot.entities).some((en) => en.name === 'creeper' &&
    en.position.distanceTo(center) < CREEPER_NEAR)
  if (!creeper) return
  const before = groundBefore(center)
  console.log(`[body] a creeper blew up at ${center.floored()} (${before.length} ground blocks around it)`)
  craters.push({ center, at: Date.now(), before })
}

// He keeps no copy of the landscape. The server says "explosion" before it sends the blocks the
// blast broke, so at that moment the world he sees (the chunks the server has sent him, as for
// any player) still has the ground as it was: he notes where it was solid, within BEFORE of the
// blast, and later fills what's gone. That's smooth whatever the lie of the land (guessing the
// ground from around the hole left a 2-block drop on one hillside and pits on a terraced one).
function groundBefore (center) {
  const c = center.floored()
  const solid = []
  for (let dx = -BEFORE; dx <= BEFORE; dx++) {
    for (let dy = -BEFORE; dy <= BEFORE; dy++) {
      for (let dz = -BEFORE; dz <= BEFORE; dz++) {
        if (dx * dx + dy * dy + dz * dz > BEFORE * BEFORE) continue
        const b = steve.bot.blockAt(c.offset(dx, dy, dz))
        if (b && isGround(b.name)) solid.push(b.position)
      }
    }
  }
  return solid
}

// When he's free (standing about or with a player, not fighting, defending them or busy), the
// nearest crater he has dirt for. (Between kills in a raid he's "following": filling a crater
// then ended the defend and left the player to it.)
const craterTick = every(1000, () => {
  const now = Date.now()
  for (let i = craters.length - 1; i >= 0; i--) if (now - craters[i].at > REMEMBER_MS) craters.splice(i, 1)
  if (!craters.length || steve.errand || steve.fighting || steve.retreating || steve.swimming || isDefending()) return
  if (!(doing('idle') || doing('following'))) return
  const here = steve.bot.entity.position
  const near = craters.filter((c) => c.center.distanceTo(here) <= HEAR && now - c.at > 2000 && // let it settle
    (!c.needsDirt || have(DIRT)))
  if (!near.length) return
  const crater = near.sort((a, b) => a.center.distanceTo(here) - b.center.distanceTo(here))[0]
  craters.splice(craters.indexOf(crater), 1)
  // Nothing of his to fill (down a cave, next to a house): he stays where he is. (He once went
  // down a ravine for a cave crater's drops, then found there was nothing to fill.)
  if (!planCrater(crater.center, crater.before).length) {
    console.log(`[body] leaving the crater at ${crater.center.floored()}: nothing of his to fill`)
    return
  }
  startFilling(crater)
})

function startFilling (crater) {
  const buddy = withWhom() // back to them afterwards
  const placed = []
  let planned = 0
  steve.errand = {
    item: DIRT,
    items: [DIRT],
    targets: new Set(),
    stop: null,
    doing: 'filling a creeper crater',
    report: (reason, extra) => {
      console.log(`[body] crater ${reason}: ${placed.length} of ${planned} dirt`)
      if (buddy && doing('idle')) become('following', { username: buddy })
      if (reason === 'no_dirt' || reason === 'out_of_dirt') {
        const told = crater.needsDirt
        craters.push({ ...crater, needsDirt: true }) // back to it when he has some
        if (told) return // he's said so already
      }
      emit({ type: 'crater', reason, placed: placed.length, left: planned - placed.length, username: buddy || '', ...extra })
    }
  }
  become('working')
  fill(steve.errand, crater, placed, (n) => { planned = n })
    .catch((err) => finishErrand('error', { error: err.message }))
}

async function fill (e, crater, placed, plan) {
  await collectAround(crater.center, PICKUP) // what the blast dropped: dirt, mostly
  if (steve.errand !== e) return
  if (e.stop) return finishErrand(e.stop)
  keepProtectionFresh()
  const cells = planCrater(crater.center, crater.before)
  plan(cells.length)
  if (!cells.length) return finishErrand('nothing_to_fill')
  if (!have(DIRT)) return finishErrand('no_dirt')
  console.log(`[body] filling a crater: ${cells.length} dirt`)
  let todo = cells
  while (todo.length) {
    const later = []
    for (const cell of todo) {
      if (e.stop) return finishErrand(e.stop)
      if (steve.errand !== e) return
      if (!have(DIRT)) return finishErrand('out_of_dirt')
      if (!FREE.has(steve.bot.blockAt(cell)?.name)) continue // something got there first
      if (await placeBlockAt(cell, DIRT)) placed.push(cell)
      else if (!steve.fighting) later.push(cell)
      await sleep(50)
    }
    if (later.length === todo.length) return finishErrand('stuck')
    todo = later // the blocks placed since may give those something to go against
  }
  finishErrand('done')
}

// The cells of the crater, lowest first: the blocks that were ground before the blast and are
// empty now. Only a crater open to the sky (one down a cave is the cave's), and never next to
// anything built.
function planCrater (center, before) {
  if (!openToSky(center.floored())) return []
  const gone = before.filter((pos) => {
    const b = steve.bot.blockAt(pos)
    return b && FREE.has(b.name) && b.name !== 'water' && !nearBuilt(pos)
  })
  return gone.length > MAX_CELLS ? [] : gone.sort((a, b) => a.y - b.y)
}

module.exports = { groundBefore, installCraters, planCrater }
