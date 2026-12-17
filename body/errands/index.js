// Errands: gathering on his own until he has enough, then reporting back.

const steve = require('../steve')
const { become, doneWorking, waitOutFight } = require('../activity')
const { holdToolFor, nextTarget, whyNone } = require('./blocks')
const { collectAround, dropsNear, pickUpDrops, unreachableDrops } = require('./pickup')
const { keepProtectionFresh, mayBreak, protectZones } = require('./protect')
const { inTheDark } = require('./torches')
const { fellTree, nextTree } = require('./trees')
const { emit } = require('../link')
const { markDug } = require('../marks')
const { onlyClimbable, walkWithinReach } = require('../moving')
const { isDay } = require('../relay')
const { RETREAT_HP } = require('../survival')
const { sleep } = require('../util')
const { have, roomFor } = require('../world')

// Everything this errand counts: one item, or several (any kind of log).
function haveAll (e) {
  return e.items.reduce((n, item) => n + have(item), 0)
}

// What he's out doing, for messages: "gathering sand", "filling a creeper crater", "building a wall".
function describe (e) {
  return e.doing || `gathering ${e.item.replace(/_/g, ' ')}`
}

function startErrand (msg) {
  if (steve.errand) return { ok: false, reason: 'busy', message: `already ${describe(steve.errand)}` }
  const targets = new Set((msg.blocks || []).filter((n) => steve.bot.registry.blocksByName[n]))
  const items = (msg.items || [msg.item]).filter((n) => steve.bot.registry.itemsByName[n])
  if (!targets.size || !items.length) return { ok: false, message: `can't gather ${msg.item}` }
  const want = Math.max(1, Math.min(Number(msg.count) || 1, 64))
  const how = ['face', 'tree', 'cave'].includes(msg.how) ? msg.how : 'surface'
  steve.errand = { item: msg.item, items, targets, want, how, start: 0, stop: null, dug: new Set(),
    startY: Math.floor(steve.bot.entity.position.y), trees: 0, planted: 0, unplanted: 0, byDay: isDay() }
  steve.errand.start = haveAll(steve.errand)
  unreachableDrops.clear()
  onlyClimbable(how === 'cave')
  become('working')
  protectZones(msg.protect)
  console.log(`[body] errand: ${want} ${msg.item} from ${[...targets].join(', ')}`)
  runErrand(steve.errand).catch((err) => finishErrand('error', { error: err.message }))
  return { ok: true, message: `off to gather ${want} ${msg.item.replace(/_/g, ' ')}` }
}

async function runErrand (e) {
  const skip = new Set() // blocks he couldn't get to or break
  let reported = 0
  while (steve.errand === e) {
    if (e.stop) return finishErrand(e.stop)
    const got = haveAll(e) - e.start
    if (got > reported) {
      reported = got
      emit({ type: 'errand_progress', item: e.item, got, want: e.want })
    }
    if (got >= e.want) return finishErrand('done')
    await waitOutFight()
    if (steve.errand !== e) return
    if (dropsNear(10)) await collectAround(steve.bot.entity.position, 10) // anything left lying about
    if (steve.bot.health <= RETREAT_HP) return finishErrand('hurt')
    if (!e.items.some(roomFor)) return finishErrand('full')
    // Sent out in daylight, he comes home when night falls, wherever he is (in a cave too: he
    // tells players no caves at night). Sent at night, he knows and carries on.
    if (e.byDay && !isDay()) return finishErrand('night')
    if (e.how === 'cave' && inTheDark() && !have('torch')) return finishErrand('dark')
    keepProtectionFresh()
    if (e.how === 'tree') {
      const tree = nextTree(e, skip)
      if (!tree) return finishErrand('none_left', e.climbNeed ? { climb_need: e.climbNeed } : {})
      console.log(`[body] felling a ${tree.wood.replace(/_/g, ' ')} tree: ${tree.logs.length} logs`)
      // A whole tree, even past the count: half a tree is a floating top.
      if (!await fellTree(tree, e)) for (const log of tree.logs) skip.add(log.toString())
      continue
    }
    const pos = nextTarget(e, skip)
    if (!pos) {
      console.log(`[body] no ${e.item} to dig: ${whyNone(e)}`)
      return finishErrand('none_left')
    }
    const block = steve.bot.blockAt(pos)
    const tool = steve.bot.pathfinder.bestHarvestTool(block)
    if (!block.canHarvest(tool ? tool.type : null)) return finishErrand('need_tool', { block: block.name })
    try {
      await walkWithinReach(pos)
      if (e.stop) continue
      const now = steve.bot.blockAt(pos)
      if (!now || !e.targets.has(now.name) || !mayBreak(now)) { skip.add(pos.toString()); continue }
      await handsFree()
      steve.hands = 'tool'
      try {
        await holdToolFor(now)
        await steve.bot.dig(now, true)
      } finally {
        steve.hands = null
      }
      e.dug.add(pos.toString())
      if (e.how === 'cave') markDug(pos)
      await pickUpDrops(pos)
    } catch (err) {
      if (steve.fighting) continue // a mob interrupted him: try the same block again afterwards
      if (!e.stop) console.log(`[body] skipping ${block.name} at ${pos}: ${err.message}`)
      skip.add(pos.toString())
    }
  }
}

function finishErrand (reason, extra = {}) {
  const e = steve.errand
  if (!e) return
  steve.errand = null
  onlyClimbable(false)
  doneWorking() // standing still, or following whoever just called him back
  if (e.report) return e.report(reason, extra) // not a gathering errand: it says how it went itself
  const got = Math.max(0, haveAll(e) - e.start)
  console.log(`[body] errand ${reason}: ${got} of ${e.want} ${e.item}`)
  const trees = e.how === 'tree' ? { trees: e.trees, planted: e.planted, unplanted: e.unplanted } : {}
  emit({ type: 'errand_done', reason, item: e.item, got, want: e.want, ...trees, ...extra })
}

// Putting up a torch takes a moment: he finishes it before he takes his pickaxe out (once the two
// overlapped and he tried to place the pickaxe on the wall).
async function handsFree () {
  for (let i = 0; i < 20 && steve.hands; i++) await sleep(100)
}

// Tell the errand to stop; it reports and ends at its next step.
function callOffErrand () {
  if (steve.errand && !steve.errand.stop) steve.errand.stop = 'stopped'
}

function stopErrand () {
  if (!steve.errand) return { ok: true, message: 'not on an errand' }
  callOffErrand()
  steve.bot.pathfinder.setGoal(null) // the walk he's on fails at once, and the errand ends
  return { ok: true, message: `stopped ${describe(steve.errand)}` }
}

module.exports = { callOffErrand, describe, finishErrand, handsFree, startErrand, stopErrand }
