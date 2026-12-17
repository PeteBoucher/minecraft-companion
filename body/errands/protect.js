// What an errand may break: natural blocks only, never near anything built or in a protected area.

const steve = require('../steve')
const { marks } = require('../marks')

// Natural ground and plants: the only blocks an errand may break, besides its own targets (which
// must also pass mayBreak). Never ores unless asked for, logs (they could be a house wall) or anything crafted.
const NATURAL = new Set(['stone', 'deepslate', 'granite', 'diorite', 'andesite', 'tuff', 'calcite', 'dirt',
  'grass_block', 'coarse_dirt', 'podzol', 'rooted_dirt', 'mud', 'clay', 'sand', 'red_sand', 'gravel', 'sandstone',
  'red_sandstone', 'snow', 'snow_block', 'short_grass', 'tall_grass', 'fern', 'large_fern', 'dead_bush',
  'moss_block', 'moss_carpet', 'netherrack'])
const isNatural = (name) => NATURAL.has(name) || name.endsWith('_leaves')
// Natural ground he can walk up: not plants, leaves or anything built.
const isGround = (name) => NATURAL.has(name) && !/_grass$|fern|bush|carpet/.test(name)
// Blocks that mean "players built this": nothing within PROTECT_GAP of one is ever broken.
// Villages are made of these too, so they're safe as well.
const BUILT = /_planks|_door|_trapdoor|_fence|_slab|_stairs|_wall|glass|_bed$|chest|barrel|furnace|smoker|crafting_table|torch|lantern|_carpet|_wool$|bricks|_sign|ladder|rail$|_concrete|glazed_terracotta|bookshelf|anvil|campfire|hopper|composter|lectern|cobblestone|smooth_|polished_|chiseled_|cut_|stripped_|farmland|dirt_path|hay_block|bell|scaffolding|flower_pot|_table$|loom|grindstone|stonecutter|cauldron|brewing_stand|beacon|jukebox|note_block|_button|lever|pressure_plate|redstone_(wire|torch|lamp|block)|repeater|comparator|piston|dispenser|dropper|observer|_banner|iron_bars|chain$|candle|shelf|copper_bulb|crafter|spawner/
const PROTECT_GAP = 2
const PROTECT_SCAN = 48 // blocks around Steve checked for builds
const PROTECT_EVERY_MS = 15000

let zones = [] // areas the brain protects (around the storage chest...): { x, y, z, r }
let nearBuilds = new Set() // "x,y,z" within PROTECT_GAP of a built block
let protectedAt = 0

function refreshProtection () {
  const ids = steve.bot.registry.blocksArray.filter((b) => BUILT.test(b.name)).map((b) => b.id)
  const set = new Set()
  for (const p of steve.bot.findBlocks({ matching: ids, maxDistance: PROTECT_SCAN, count: 4000 })) {
    const key = p.toString()
    if (marks.torches.has(key) || marks.sealed.has(key) || marks.chests.has(key)) continue // his own torch, seal or mine chest
    for (let dx = -PROTECT_GAP; dx <= PROTECT_GAP; dx++) {
      for (let dy = -PROTECT_GAP; dy <= PROTECT_GAP; dy++) {
        for (let dz = -PROTECT_GAP; dz <= PROTECT_GAP; dz++) set.add(`${p.x + dx},${p.y + dy},${p.z + dz}`)
      }
    }
  }
  nearBuilds = set
  protectedAt = Date.now()
}

// Areas the brain asks him to keep clear of (around the storage chest...).
function protectZones (list) {
  zones = (list || []).map((z) => ({ x: Number(z.x), y: Number(z.y), z: Number(z.z), r: Number(z.r) }))
  refreshProtection()
}

function keepProtectionFresh () {
  if (Date.now() - protectedAt > PROTECT_EVERY_MS) refreshProtection()
}

function inZone (p) {
  return zones.some((z) => (p.x - z.x) ** 2 + (p.y - z.y) ** 2 + (p.z - z.z) ** 2 <= z.r * z.r)
}

// May Steve break this block? Used for the errand's own targets and by the pathfinder for
// anything in his way.
function mayBreak (block) {
  if (!block || !block.position) return false
  const name = block.name
  const own = marks.sealed.has(block.position.toString()) // a block he sealed a mine with
  if (!isNatural(name) && !own && !(steve.errand && steve.errand.targets.has(name))) return false
  if (name.endsWith('_leaves') && String(block.getProperties().persistent) === 'true') return false // player-placed
  const p = block.position
  return !nearBuilds.has(`${p.x},${p.y},${p.z}`) && !inZone(p) && !inSpawnArea(p)
}

// The server's spawn protection (spawn-protection in server.properties, 16 unless set): only ops
// can break blocks this close to the world spawn, and he isn't one. His digs there looked fine to
// him but the server put every block back, so his mine stopped at the second step.
const SPAWN_PROTECTION = Number(process.env.SPAWN_PROTECTION ?? 16)
function inSpawnArea (p, spawn = steve.bot?.spawnPoint, radius = SPAWN_PROTECTION) {
  if (!spawn || radius <= 0) return false
  return Math.max(Math.abs(p.x - spawn.x), Math.abs(p.z - spawn.z)) <= radius
}

// Next to something built, or in a protected area: he leaves it as it is (a creeper hole in a
// house wall is for its owner to mend).
function nearBuilt (p) {
  return nearBuilds.has(`${p.x},${p.y},${p.z}`) || inZone(p)
}

module.exports = { SPAWN_PROTECTION, inSpawnArea, isGround, keepProtectionFresh, mayBreak, nearBuilt, protectZones }
