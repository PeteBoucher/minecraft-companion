// Questions about blocks and his inventory, shared by scouting, archaeology and errands.

const { Vec3 } = require('vec3')
const steve = require('./steve')

const AIRY = new Set(['air', 'cave_air', 'water'])
// A block players could actually see: open to air or water on some side (no x-ray ore hints).
function exposed (pos, dug = null) { // dug: holes he made himself don't count
  return [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]].some(([dx, dy, dz]) => {
    const b = steve.bot.blockAt(pos.offset(dx, dy, dz))
    return b && AIRY.has(b.name) && !dug?.has(b.position.toString())
  })
}

// Logs only count as a tree with natural leaves above (log walls of houses don't). Leaves
// that players place are "persistent"; leaves that grew with the tree aren't. A tall trunk
// (giant jungle and spruce) is followed up to where its leaves start.
const TRUNK_MAX = 40
function inTree (pos) {
  const wood = steve.bot.blockAt(pos)?.name
  let top = pos
  for (let i = 0; i < TRUNK_MAX && steve.bot.blockAt(top.offset(0, 1, 0))?.name === wood; i++) top = top.offset(0, 1, 0)
  const naturalLeavesAround = (at, from, to) => {
    for (let dy = from; dy <= to; dy++) {
      for (let dx = -2; dx <= 2; dx++) {
        for (let dz = -2; dz <= 2; dz++) {
          const b = steve.bot.blockAt(at.offset(dx, dy, dz))
          if (b && b.name.endsWith('_leaves') && String(b.getProperties().persistent) === 'false') return true
        }
      }
    }
    return false
  }
  return naturalLeavesAround(pos, 0, 7) || (top.y - pos.y > 4 && naturalLeavesAround(top, -3, 3))
}

// Air (or plants) all the way up: outside, not under an overhang or in a cave.
function openToSky (pos) {
  for (let y = pos.y; y < pos.y + 64; y++) {
    const b = steve.bot.blockAt(new Vec3(pos.x, y, pos.z))
    if (!b) return true // above the loaded world
    if (b.boundingBox !== 'empty' && !b.name.endsWith('_leaves')) return false
  }
  return true
}

// Next to water, or under it: digging there is five times slower (more while swimming).
function wet (pos) {
  return [[0, 1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]].some(([dx, dy, dz]) => {
    const b = steve.bot.blockAt(pos.offset(dx, dy, dz))
    return b && (b.name === 'water' || String(b.getProperties().waterlogged) === 'true')
  })
}

const CONTAINERS = new Set(['chest', 'trapped_chest', 'barrel'])

function have (item) {
  return steve.bot.inventory.items().filter((i) => i.name === item).reduce((n, i) => n + i.count, 0)
}

// An empty slot, or a stack of this item that isn't full yet.
function roomFor (item) {
  const stackSize = steve.bot.registry.itemsByName[item]?.stackSize ?? 64
  return steve.bot.inventory.emptySlotCount() > 0 || steve.bot.inventory.items().some((i) => i.name === item && i.count < stackSize)
}

// The ids of these block names (for findBlocks), skipping any this version doesn't have.
function blockIds (names) {
  return [...names].map((n) => steve.bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
}

module.exports = { blockIds, CONTAINERS, exposed, have, inTree, openToSky, roomFor, wet }
