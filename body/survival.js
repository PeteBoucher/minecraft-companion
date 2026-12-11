// Staying alive: swimming, and backing off when hurt.

const steve = require('./steve')
const { resume } = require('./activity')
const { emit } = require('./link')
const { weaponTick } = require('./weapons')

function installSurvival () {
  steve.bot.on('physicsTick', swim)
  steve.bot.on('physicsTick', weaponTick)
  steve.bot.on('health', watchHealth)
}

let lastGasp = 0
function swim () {
  const wet = steve.bot.entity.isInWater || steve.bot.entity.isInLava
  if (wet) steve.bot.setControlState('jump', true) // every tick: the pathfinder resets controls
  else if (steve.swimming) steve.bot.setControlState('jump', false)
  steve.swimming = wet
  if (wet && steve.bot.oxygenLevel !== undefined && steve.bot.oxygenLevel < 6 && Date.now() - lastGasp > 10000) {
    lastGasp = Date.now()
    console.log('[body] running out of air')
    steve.bot.pathfinder.setGoal(null)
    emit({ type: 'path_failed', reason: 'drowning' })
  }
}

// At 4 hearts Steve stops fighting and stays by his player until he's healed (the brain keeps
// him fed, so he heals like a player does).
const RETREAT_HP = 8
const BRAVE_HP = 14

function watchHealth () {
  if (steve.bot.health <= 0) return
  if (!steve.retreating && steve.bot.health <= RETREAT_HP) {
    steve.retreating = true
    console.log(`[body] hurt (${steve.bot.health}), backing off`)
    if (steve.fighting) { steve.fighting = null; resume() }
    emit({ type: 'hurt', health: Math.round(steve.bot.health) })
  } else if (steve.retreating && steve.bot.health >= BRAVE_HP) {
    steve.retreating = false
    console.log('[body] healed, ready to fight again')
  }
}

module.exports = { RETREAT_HP, installSurvival }
