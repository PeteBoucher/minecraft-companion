// Doors and gates: opening them on the way and closing them behind him, and on request.

const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { doneShowing, resume } = require('./activity')
const { withTimeout } = require('./util')

function woodenDoorIds () {
  return steve.bot.registry.blocksArray.filter((b) => b.name.endsWith('_door') && b.name !== 'iron_door').map((b) => b.id)
}

// The pathfinder's own path array. It drops nodes as Steve reaches them, so it always holds
// what's still ahead of him. Cleared when the pathfinder starts over or stops.
let livePath = []
const openedByUs = new Map() // "x,y,z" -> pos, for doors Steve opened and should close again
const lastDoorUse = new Map() // "x,y,z" -> time, so no door is flipped more than once a second

function installDoors () {
  steve.bot.on('physicsTick', openDoorsOnTheWay)
  noteGatesWeOpen()
  steve.bot.on('path_reset', () => { livePath = [] })
  steve.bot.on('path_stop', () => { livePath = [] })
  steve.bot.on('path_update', (r) => { livePath = r.path })
}

function isOpen (block) {
  return String(block.getProperties().open) === 'true'
}

// Is this door cell among the next few steps of Steve's path?
function doorAhead (pos, steps) {
  return livePath.slice(0, steps).some((n) => Math.floor(n.x) === pos.x && Math.floor(n.z) === pos.z && Math.abs(Math.floor(n.y) - pos.y) <= 1)
}

// Is Steve's body (0.6 wide) completely out of the door's block?
function clearOf (pos) {
  const p = steve.bot.entity.position
  const margin = 0.35
  return p.x + margin < pos.x || p.x - margin > pos.x + 1 || p.z + margin < pos.z || p.z - margin > pos.z + 1
}

// A door flipped this often is a loop (following someone through it while his path keeps being
// recalculated): he leaves it open and doesn't touch it for a while.
const FLIP_LIMIT = 4
const FLIP_WINDOW_MS = 15000
const LEAVE_ALONE_MS = 60000
const doorFlips = new Map() // "x,y,z" -> recent times he opened or closed it
const leftAlone = new Map() // "x,y,z" -> until when

function useDoor (door, key, now) {
  lastDoorUse.set(key, now)
  const flips = (doorFlips.get(key) || []).filter((t) => now - t < FLIP_WINDOW_MS)
  flips.push(now)
  doorFlips.set(key, flips)
  if (flips.length > FLIP_LIMIT) {
    leftAlone.set(key, now + LEAVE_ALONE_MS)
    openedByUs.delete(key)
    doorFlips.delete(key)
    console.log(`[body] kept opening and closing the ${door.name} at ${key}; leaving it open for a minute`)
    if (isOpen(door)) return
  }
  steve.bot.activateBlock(door).catch(() => {})
}

function leftAloneNow (key, now) {
  if ((leftAlone.get(key) ?? 0) > now) return true
  leftAlone.delete(key)
  return false
}

let doorRequest = false // a player asked for this door: it isn't Steve's to close again

// The pathfinder opens fence gates by itself (canOpenDoors) but never shuts them, so animals got
// out of pens Steve followed someone into. Note each closed gate it opens; openDoorsOnTheWay
// closes it again once he's through, like his doors. Gates someone else left open stay open.
function noteGatesWeOpen () {
  if (steve.bot._gateWatch) return // once per bot, not on every respawn
  steve.bot._gateWatch = true
  const activate = steve.bot.activateBlock.bind(steve.bot)
  steve.bot.activateBlock = (block, ...rest) => {
    if (!doorRequest && block && block.name.endsWith('_fence_gate') && !isOpen(block)) {
      const key = block.position.toString()
      openedByUs.set(key, block.position)
      lastDoorUse.set(key, Date.now())
      console.log(`[body] opened ${block.name} at ${key} on the way; will close it behind him`)
    }
    return activate(block, ...rest)
  }
}

// Open closed wooden doors that are on the path just ahead; close the ones we opened once
// they're no longer ahead and Steve is out of the doorway. Doors not on the path are never
// touched (opening every nearby door made Steve reopen one he'd just closed, forever).
function openDoorsOnTheWay () {
  const now = Date.now()
  const ready = (key) => now - (lastDoorUse.get(key) ?? 0) > 1000
  for (const [key, pos] of openedByUs) {
    const door = steve.bot.blockAt(pos)
    if (!door || !(door.name.endsWith('_door') || door.name.endsWith('_fence_gate'))) { openedByUs.delete(key); continue }
    if (leftAloneNow(key, now)) { openedByUs.delete(key); continue }
    // Well past it, not just out of the doorway: his path is often empty for a moment while it's
    // being recalculated, and closing then made him flip the door forever.
    const past = steve.bot.entity.position.distanceTo(pos.offset(0.5, 0, 0.5)) >= 2
    if (doorAhead(pos, 6) || !clearOf(pos) || !past || !ready(key)) continue
    if (isOpen(door)) {
      useDoor(door, key, now)
      if (door.name.endsWith('_fence_gate')) console.log(`[body] closed ${door.name} at ${key} behind him`)
    }
    openedByUs.delete(key)
    return
  }
  if (!steve.bot.pathfinder.isMoving()) return
  for (const pos of steve.bot.findBlocks({ matching: woodenDoorIds(), maxDistance: 3, count: 6 })) {
    const key = pos.toString()
    const door = steve.bot.blockAt(pos)
    if (!door || door.getProperties().half !== 'lower' || isOpen(door) || !ready(key) || leftAloneNow(key, now)) continue
    if (!doorAhead(pos, 4)) continue
    openedByUs.set(key, pos)
    useDoor(door, key, now)
    return
  }
}

// Asked to open or close a door: the nearest wooden door, trapdoor or fence gate within
// DOOR_RANGE that isn't already that way. Walks within reach first if he has to.
const DOOR_RANGE = 8
const REACH = 4
function isOpenable (b) {
  return (b.name.endsWith('_door') || b.name.endsWith('_trapdoor') || b.name.endsWith('_fence_gate'))
}

async function useDoorOnRequest (msg) {
  const open = msg.action === 'open'
  const want = open ? 'open' : 'close'
  const found = steve.bot.findBlocks({ matching: (b) => isOpenable(b), maxDistance: DOOR_RANGE, count: 20 })
    .map((pos) => steve.bot.blockAt(pos))
    .filter((b) => b && !(b.name.endsWith('_door') && b.getProperties().half === 'upper'))
  if (!found.length) return { ok: false, message: `no door, trapdoor or gate within ${DOOR_RANGE} blocks of Steve` }
  const wooden = found.filter((b) => !b.name.startsWith('iron_'))
  const todo = wooden.filter((b) => isOpen(b) !== open)
  if (!todo.length) {
    if (wooden.length) return { ok: true, message: `the ${wooden[0].name.replace(/_/g, ' ')} next to Steve is already ${open ? 'open' : 'closed'}` }
    return { ok: false, message: 'only iron doors here; those need a button or lever' }
  }
  const eyes = steve.bot.entity.position.offset(0, 1.6, 0)
  todo.sort((a, b) => a.position.distanceTo(eyes) - b.position.distanceTo(eyes))
  const door = todo[0]
  const key = door.position.toString()
  const name = door.name.replace(/_/g, ' ')
  if (door.position.offset(0.5, 0.5, 0.5).distanceTo(eyes) > REACH) {
    doneShowing()
    steve.fighting = null
    try {
      await withTimeout(steve.bot.pathfinder.goto(new goals.GoalNear(door.position.x, door.position.y, door.position.z, 2)), 10000)
    } catch (e) {
      resume()
      return { ok: false, message: `couldn't get to the ${name}` }
    }
  }
  try {
    if (!open && !clearOf(door.position)) return { ok: false, message: `Steve is standing in the ${name}'s way` }
    openedByUs.delete(key) // it's the player's door now: don't flip it back later
    lastDoorUse.set(key, Date.now())
    doorRequest = true
    try {
      await steve.bot.activateBlock(steve.bot.blockAt(door.position))
    } finally {
      doorRequest = false
    }
    return { ok: true, message: `${open ? 'opened' : 'closed'} the ${name}` }
  } finally {
    resume() // back to following whoever he was with (or standing still)
  }
}

module.exports = { installDoors, useDoorOnRequest, woodenDoorIds }
