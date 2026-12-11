// Looking for things for the brain: the nearest block or mob of a kind, the chest a player means.

const steve = require('./steve')
const { playerEntity } = require('./players')
const { CONTAINERS, exposed, inTree } = require('./world')

function scout (msg) {
  const radius = Math.min(Number(msg.radius) || 24, 32)
  const me = steve.bot.entity.position
  let best = null
  const consider = (kind, name, pos) => {
    const d = pos.distanceTo(me)
    if (!best || d < best.d) best = { kind, name, pos, d }
  }
  const ids = (msg.blocks || []).map((n) => steve.bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  if (ids.length) {
    for (const pos of steve.bot.findBlocks({ matching: ids, maxDistance: radius, count: 64 })) {
      const name = steve.bot.blockAt(pos).name
      if (exposed(pos) && (!name.endsWith('_log') || inTree(pos))) consider('block', name, pos)
    }
  }
  const mobs = new Set(msg.mobs || [])
  for (const e of Object.values(steve.bot.entities)) {
    if (e.name && mobs.has(e.name) && e.position.distanceTo(me) <= radius) consider('mob', e.name, e.position.floored())
  }
  if (!best) return { ok: false, message: 'nothing like that nearby' }
  const { kind, name, pos, d } = best
  return { ok: true, message: `${name} ${Math.round(d)} blocks away`, found: { kind, name, x: pos.x, y: pos.y, z: pos.z, distance: Math.round(d) } }
}

// The chest (or barrel) a player is looking at, or else the nearest one next to them.
function lookTarget (msg) {
  const target = playerEntity(msg.username)
  if (target.error) return { ok: false, message: target.error }
  let block = steve.bot.blockAtEntityCursor(target.entity, 6)
  if (!block || !CONTAINERS.has(block.name)) {
    const ids = [...CONTAINERS].map((n) => steve.bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
    const pos = steve.bot.findBlocks({ point: target.entity.position, matching: ids, maxDistance: 4, count: 1 })[0]
    block = pos ? steve.bot.blockAt(pos) : null
  }
  if (!block) return { ok: false, message: `no chest or barrel next to ${target.username}` }
  const { x, y, z } = block.position
  return { ok: true, message: `${block.name.replace(/_/g, ' ')} at ${x} ${y} ${z}`, block: { name: block.name, x, y, z } }
}

module.exports = { lookTarget, scout }
