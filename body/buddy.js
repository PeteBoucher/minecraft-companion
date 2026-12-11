// Being a buddy: following, showing a find, guarding the player and fighting for them.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { playerEntity, withPlayer } = require('./players')
const { sleep } = require('./util')
const { holdBestWeapon } = require('./weapons')

const NOT_MOBS = new Set(['player', 'projectile', 'other', 'object', 'orb', 'living']) // living = armour stands
// minecraft-data types these as plain 'mob', but they attack players
const ALSO_HOSTILE = new Set(['ghast', 'magma_cube', 'phantom', 'shulker', 'slime', 'ender_dragon', 'hoglin'])

function nearbyMobs (target, radius = 24) {
  const counts = { hostile: {}, other: {} }
  for (const e of Object.values(steve.bot.entities)) {
    if (e === steve.bot.entity || NOT_MOBS.has(e.type) || !e.name) continue
    if (e.position.distanceTo(target.entity.position) > radius) continue
    const group = e.type === 'hostile' || ALSO_HOSTILE.has(e.name) ? counts.hostile : counts.other
    group[e.name] = (group[e.name] || 0) + 1
  }
  const list = (g) => Object.entries(g).map(([name, n]) => `${n} ${name.replace(/_/g, ' ')}`).join(', ')
  const hostile = list(counts.hostile)
  const other = list(counts.other)
  return {
    ok: true,
    message: `within ${radius} blocks of ${target.username}: ` +
      (hostile ? `hostile mobs: ${hostile}` : 'no hostile mobs') +
      (other ? `; other creatures: ${other}` : '')
  }
}

let lastTick = 0
let lastHit = 0
const spare = new Set() // the player's defeat-challenge mobs: theirs to defeat, not Steve's
const unreachable = new Map() // entity id -> time Steve gave up reaching it
// Hostile, but hitting them makes things worse (explosions, angry endermen and piglins) or they're bosses.
const NEVER_ATTACK = new Set(['creeper', 'enderman', 'zombified_piglin', 'piglin', 'warden', 'ender_dragon', 'wither', 'ghast', 'phantom', 'shulker'])

function installBuddy () {
  steve.bot.on('physicsTick', companionTick)
}

function resume () {
  if (steve.showing) {
    steve.bot.pathfinder.setGoal(new goals.GoalNear(steve.showing.pos.x, steve.showing.pos.y, steve.showing.pos.z, 2))
    return
  }
  const buddy = steve.following && playerEntity(steve.following)
  if (buddy && buddy.entity) steve.bot.pathfinder.setGoal(new goals.GoalFollow(buddy.entity, 2), true)
  else steve.bot.pathfinder.setGoal(null)
}

function isHostile (e) {
  return (e.type === 'hostile' || ALSO_HOSTILE.has(e.name)) && !NEVER_ATTACK.has(e.name)
}

// Mobs that attack from a distance: Steve goes after them when they're further from the player.
const RANGED = new Set(['skeleton', 'stray', 'bogged', 'pillager', 'witch', 'blaze', 'drowned'])
const GUARD_MELEE = 10 // blocks from the player: zombies, spiders, ... this close get chased off
const GUARD_RANGED = 16 // skeletons shoot from further away
const GUARD_STEVE = 5 // anything this close to Steve himself
const CHASE_MAX = 24 // never run further than this from Steve's spot to start a fight
const BUDDY_LEASH = 24 // drop a fight when the player gets this far away, so Steve doesn't lose them

function guardedPlayer () {
  const name = steve.showing ? steve.showing.username : steve.following
  const buddy = name && playerEntity(name)
  return buddy && buddy.entity ? buddy.entity : null
}

// On an errand: the nearest hostile mob close enough to Steve to be a danger to him.
function threatToSteve () {
  const me = steve.bot.entity.position
  let best = null
  for (const e of Object.values(steve.bot.entities)) {
    if (!e.name || !isHostile(e) || Date.now() - (unreachable.get(e.id) ?? 0) < 30000) continue
    const d = e.position.distanceTo(me)
    if (d < GUARD_STEVE && (!best || d < best.d)) best = { e, d }
  }
  return best && best.e
}

async function waitOutFight () {
  while (steve.fighting && steve.errand) await sleep(250)
}

// The hostile mob most threatening to the player Steve is with: the one closest to them.
function findThreat () {
  const buddy = guardedPlayer()
  if (!buddy) return null
  const me = steve.bot.entity.position
  let best = null
  for (const e of Object.values(steve.bot.entities)) {
    if (!e.name || !isHostile(e) || spare.has(e.name)) continue
    if (Date.now() - (unreachable.get(e.id) ?? 0) < 30000) continue
    const d = e.position.distanceTo(me)
    const toBuddy = e.position.distanceTo(buddy.position)
    const near = toBuddy < (RANGED.has(e.name) ? GUARD_RANGED : GUARD_MELEE) || d < GUARD_STEVE
    if (near && d < CHASE_MAX && (!best || toBuddy < best.toBuddy)) best = { e, toBuddy }
  }
  return best && best.e
}

function stay () {
  steve.following = steve.showing = steve.fighting = null
  steve.bot.pathfinder.setGoal(null)
  return { ok: true, message: 'stopped and staying put' }
}

// Walk over to a find, wait for the player there, then follow them again.
function show (msg) {
  return withPlayer(msg, (target) => {
    const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
    steve.showing = { pos, username: target.username, until: Date.now() + 45000 }
    steve.fighting = null
    steve.following = target.username
    resume()
    return { ok: true, message: `walking over to show ${target.username}` }
  })
}

// Come over and stay with them (guarding them too) until told to stay or wait.
function comeTo (msg) {
  return withPlayer(msg, (target) => {
    const distance = Math.round(steve.bot.entity.position.distanceTo(target.entity.position))
    steve.following = target.username
    steve.showing = steve.fighting = null
    steve.bot.pathfinder.setGoal(new goals.GoalFollow(target.entity, 2), true)
    return { ok: true, message: `walking to ${target.username}, ${distance} blocks away, and staying with them` }
  })
}

function follow (msg) {
  return withPlayer(msg, (target) => {
    const distance = Math.round(steve.bot.entity.position.distanceTo(target.entity.position))
    steve.following = target.username
    steve.showing = steve.fighting = null
    steve.bot.pathfinder.setGoal(new goals.GoalFollow(target.entity, 2), true)
    return { ok: true, message: `following ${target.username}, ${distance} blocks away` }
  })
}

function guard (msg) {
  spare.clear()
  for (const name of msg.spare || []) spare.add(String(name))
  return { ok: true, message: spare.size ? `leaving ${[...spare].join(', ')} for the players` : 'guarding' }
}

function companionTick () {
  const now = Date.now()
  if (now - lastTick < 250) return
  lastTick = now
  if (steve.fighting) {
    const buddy = guardedPlayer()
    const gone = !steve.bot.entities[steve.fighting.id] || steve.fighting.position.distanceTo(steve.bot.entity.position) > CHASE_MAX ||
      (buddy && buddy.position.distanceTo(steve.bot.entity.position) > BUDDY_LEASH)
    if (gone) { steve.fighting = null; resume(); return }
    const d = steve.fighting.position.distanceTo(steve.bot.entity.position)
    if (d < 3.2) {
      steve.bot.lookAt(steve.fighting.position.offset(0, steve.fighting.height * 0.8, 0), true).catch(() => {})
      if (now - lastHit > 650) { lastHit = now; steve.bot.attack(steve.fighting) } // sword cooldown
    }
    return
  }
  if (steve.errand && !steve.retreating) {
    // Out on his own: nobody to guard, but he stands up for himself. The errand waits.
    const threat = threatToSteve()
    if (threat) {
      steve.fighting = threat
      holdBestWeapon()
      console.log(`[body] defending himself from ${threat.name}`)
      steve.bot.pathfinder.setGoal(new goals.GoalFollow(threat, 1), true)
      return
    }
  }
  if ((steve.following || steve.showing) && !steve.retreating) {
    const threat = findThreat()
    if (threat) {
      steve.fighting = threat
      holdBestWeapon()
      console.log(`[body] fighting ${threat.name}`)
      steve.bot.pathfinder.setGoal(new goals.GoalFollow(threat, 1), true)
      return
    }
  }
  if (steve.showing) {
    const buddy = playerEntity(steve.showing.username)
    const arrived = buddy.entity && buddy.entity.position.distanceTo(steve.showing.pos) < 4
    if (arrived || now > steve.showing.until) { steve.showing = null; resume(); return }
    if (!steve.bot.pathfinder.isMoving()) steve.bot.lookAt(steve.showing.pos.offset(0.5, 0.5, 0.5)).catch(() => {})
  }
}

module.exports = { comeTo, follow, guard, guardedPlayer, installBuddy, nearbyMobs, resume, show, stay, unreachable, waitOutFight }
