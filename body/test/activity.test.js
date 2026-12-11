const { test, beforeEach } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const steve = require('../steve')
const activity = require('../activity')
const { act } = require('../commands')

// Just enough of a bot to see where the pathfinder is sent.
let goals
function fakeBot () {
  goals = []
  const alex = { position: new Vec3(10, 65, 0) }
  steve.bot = {
    entity: { position: new Vec3(0, 65, 0) },
    players: { Alex: { username: 'Alex', entity: alex } },
    entities: {},
    pathfinder: { setGoal: (g) => goals.push(g), isMoving: () => true }
  }
  return alex
}
const lastGoal = () => goals[goals.length - 1]
const goalName = () => lastGoal() && lastGoal().constructor.name

beforeEach(() => {
  fakeBot()
  steve.fighting = null
  steve.errand = null
  activity.become('idle')
})

test('follow, then stay', () => {
  assert.equal(act({ cmd: 'follow', username: 'alex' }).ok, true)
  assert.equal(activity.doing('following'), true)
  assert.equal(activity.withWhom(), 'Alex')
  assert.equal(goalName(), 'GoalFollow')
  act({ cmd: 'stay' })
  assert.equal(activity.doing('idle'), true)
  assert.equal(activity.withWhom(), null)
  assert.equal(lastGoal(), null)
})

test('showing a find, then back to following that player', () => {
  act({ cmd: 'show', username: 'Alex', x: 20, y: 64, z: 5 })
  assert.equal(activity.doing('showing'), true)
  assert.equal(activity.withWhom(), 'Alex', 'he guards the player while showing them')
  assert.equal(goalName(), 'GoalNear')
  activity.doneShowing()
  assert.equal(activity.doing('following'), true)
  assert.equal(goalName(), 'GoalFollow')
})

test('a fight is dropped by a new command, and resume goes back to what he was doing', () => {
  act({ cmd: 'show', username: 'Alex', x: 20, y: 64, z: 5 })
  steve.fighting = { id: 1 }
  activity.resume() // the fight is over
  assert.equal(goalName(), 'GoalNear', 'still on his way to show the find')
  act({ cmd: 'come_to', username: 'Alex' })
  assert.equal(steve.fighting, null)
})

test('called back mid-errand: he follows at once, and the errand winds down and reports', () => {
  steve.errand = { item: 'dirt', stop: null }
  activity.become('working')
  act({ cmd: 'follow', username: 'Alex' })
  assert.equal(steve.errand.stop, 'stopped', 'the errand is told to stop')
  assert.equal(activity.doing('following'), true)
  activity.doneWorking() // the errand reports and ends
  assert.equal(activity.doing('following'), true, 'still following whoever called him back')
  assert.equal(goalName(), 'GoalFollow')
})

test('an errand that ends by itself leaves him standing still', () => {
  steve.errand = { item: 'dirt', stop: null }
  activity.become('working')
  activity.doneWorking()
  assert.equal(activity.doing('idle'), true)
  assert.equal(lastGoal(), null)
})

test('commands that are not moves leave an errand alone', () => {
  steve.errand = { item: 'dirt', stop: null }
  activity.become('working')
  act({ cmd: 'guard', spare: [] })
  assert.equal(steve.errand.stop, null)
  assert.equal(activity.doing('working'), true)
})

test('an unknown player is an error, and changes nothing', () => {
  act({ cmd: 'follow', username: 'Alex' })
  assert.equal(act({ cmd: 'follow', username: 'Nobody' }).ok, false)
  assert.equal(activity.withWhom(), 'Alex')
})

test('a fight ends: back to what he was doing', () => {
  act({ cmd: 'follow', username: 'Alex' })
  steve.fighting = { id: 1 }
  activity.endFight()
  assert.equal(steve.fighting, null)
  assert.equal(goalName(), 'GoalFollow')
})

test('showing ends when the player gets there, or after waiting long enough', () => {
  act({ cmd: 'show', username: 'Alex', x: 20, y: 64, z: 5 })
  activity.watchShowing(Date.now())
  assert.equal(activity.doing('showing'), true, 'still waiting for Alex')
  steve.bot.players.Alex.entity.position = new Vec3(21, 64, 5)
  activity.watchShowing(Date.now())
  assert.equal(activity.doing('following'), true, 'Alex came over')
  act({ cmd: 'show', username: 'Alex', x: 40, y: 64, z: 5 })
  activity.watchShowing(Date.now() + 46000)
  assert.equal(activity.doing('following'), true, 'gave up waiting')
})

test('when he cannot get somewhere, who deals with it', () => {
  act({ cmd: 'show', username: 'Alex', x: 20, y: 64, z: 5 })
  assert.equal(activity.lostTheWay(), true, 'showing: give up on the spot and follow')
  assert.equal(activity.doing('following'), true)
  assert.equal(activity.lostTheWay(), false, 'following: the brain hears about it')
  steve.errand = { item: 'dirt', stop: null }
  activity.become('working')
  assert.equal(activity.lostTheWay(), true, 'on an errand: he tries another block')
})

test('every() runs at most once per interval', () => {
  const { every } = require('../util')
  let n = 0
  const tick = every(60000, () => n++)
  tick(); tick(); tick()
  assert.equal(n, 1)
})
