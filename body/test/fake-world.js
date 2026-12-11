// A tiny stand-in for mineflayer's world, for testing Steve's block rules without a server.
// Blocks are set by name; anything not set is air. Block ids are just the names.

const { Vec3 } = require('vec3')
const steve = require('../steve')

const EMPTY = /^(air|cave_air|water|short_grass|tall_grass|fern)$/

function fakeWorld ({ at = new Vec3(0, 65, 0) } = {}) {
  const blocks = new Map() // "x,y,z" -> { name, props }
  const lights = new Map() // "x,y,z" -> { light, skyLight }; unset is pitch dark
  const key = (p) => `${p.x},${p.y},${p.z}`
  const block = (pos) => {
    const p = new Vec3(pos.x, pos.y, pos.z).floored()
    const b = blocks.get(key(p))
    const name = b ? b.name : 'air'
    return {
      name,
      position: p,
      boundingBox: EMPTY.test(name) ? 'empty' : 'block',
      light: lights.get(key(p))?.light ?? 0,
      skyLight: lights.get(key(p))?.skyLight ?? 0,
      getProperties: () => ({ persistent: false, ...(b && b.props) })
    }
  }
  const names = () => [...new Set([...blocks.values()].map((b) => b.name))]
  const bot = {
    entity: { position: at },
    blockAt: block,
    registry: {
      get blocksByName () { return Object.fromEntries(names().map((n) => [n, { name: n, id: n }])) },
      get blocksArray () { return names().map((n) => ({ name: n, id: n })) }
    },
    findBlocks ({ matching, useExtraInfo, maxDistance = 64, count = 1, point }) {
      const from = point || bot.entity.position
      const want = typeof matching === 'function' ? matching : (b) => [].concat(matching).includes(b.name)
      return [...blocks.keys()]
        .map((k) => block(new Vec3(...k.split(',').map(Number))))
        .filter((b) => want(b) && b.position.distanceTo(from) <= maxDistance && (!useExtraInfo || useExtraInfo(b)))
        .sort((a, b) => a.position.distanceTo(from) - b.position.distanceTo(from))
        .slice(0, count)
        .map((b) => b.position)
    }
  }
  const world = {
    bot,
    set (x, y, z, name, props) { blocks.set(key({ x, y, z }), { name, props }); return world },
    lit (x, y, z, light, skyLight = 0) { lights.set(key({ x, y, z }), { light, skyLight }); return world },
    // Flat grass from -r to r at height y.
    ground (r = 24, y = 64) {
      for (let x = -r; x <= r; x++) for (let z = -r; z <= r; z++) world.set(x, y, z, 'grass_block')
      return world
    },
    // A trunk `size` wide (1 or 2) and `height` tall standing on the ground, with a ball of leaves on top.
    tree (x, z, height, { wood = 'oak_log', size = 1, leaves = true, y = 65 } = {}) {
      const kind = wood.replace(/_log$/, '')
      if (leaves) {
        const top = y + height - 1
        for (let dx = -2; dx <= size + 1; dx++) {
          for (let dz = -2; dz <= size + 1; dz++) {
            for (let dy = -1; dy <= 1; dy++) world.set(x + dx, top + dy, z + dz, `${kind}_leaves`)
          }
        }
      }
      for (let h = 0; h < height; h++) {
        for (let dx = 0; dx < size; dx++) for (let dz = 0; dz < size; dz++) world.set(x + dx, y + h, z + dz, wood)
      }
      return world
    }
  }
  steve.bot = bot
  return world
}

module.exports = { fakeWorld }
