// Archaeology: spotting suspicious sand and gravel near the player.

const steve = require('./steve')
const { guardedPlayer } = require('./buddy')
const { emit } = require('./link')
const { nearestPlayerTo } = require('./players')
const { exposed } = require('./world')

// Trail ruins and desert temples hide treasure in suspicious gravel and sand. Only a brush gets
// it out; breaking the block any other way destroys it. Steve tells the brain when a player
// breaks one, and when an uncovered one is near the player he's with, so he can suggest a brush.
const SUSPICIOUS = new Set(['suspicious_gravel', 'suspicious_sand'])
const DIG_REACH = 6
const SPOT_RADIUS = 12
const SPOT_AGAIN_MS = 10 * 60 * 1000
const SAME_SITE = 48
let spotted = [] // { pos, at }: dig sites already pointed out
let lastDigScan = 0

function installArchaeology () {
  steve.bot.on('blockUpdate', watchDigs)
  steve.bot.on('physicsTick', digScanTick)
}

function watchDigs (oldBlock, newBlock) {
  if (!oldBlock || !newBlock || !SUSPICIOUS.has(oldBlock.name)) return
  // Brushing turns it into plain gravel or sand; breaking it leaves air.
  if (newBlock.name !== 'air' && newBlock.name !== 'cave_air') return
  const player = nearestPlayerTo(oldBlock.position, DIG_REACH)
  if (player) emit({ type: 'dig_site', what: 'broke', username: player.username, block: oldBlock.name })
}

function digScanTick () {
  const now = Date.now()
  if (now - lastDigScan > 5000) { lastDigScan = now; scanForDigSite() }
}

function scanForDigSite () {
  const name = steve.showing ? steve.showing.username : steve.following
  const buddy = guardedPlayer()
  if (!buddy) return
  const now = Date.now()
  spotted = spotted.filter((s) => now - s.at < SPOT_AGAIN_MS)
  const ids = [...SUSPICIOUS].map((n) => steve.bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  const found = steve.bot.findBlocks({ point: buddy.position, matching: ids, maxDistance: SPOT_RADIUS, count: 8 })
    .find((pos) => exposed(pos))
  if (!found || spotted.some((s) => s.pos.distanceTo(found) < SAME_SITE)) return
  spotted.push({ pos: found, at: now })
  const block = steve.bot.blockAt(found).name
  console.log(`[body] ${block} near ${name}`)
  emit({ type: 'dig_site', what: 'spotted', username: name, block, distance: Math.round(found.distanceTo(buddy.position)) })
}

module.exports = { installArchaeology }
