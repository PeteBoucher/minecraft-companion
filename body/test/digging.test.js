const { test, beforeEach } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const steve = require('../steve')
const { fakeWorld } = require('./fake-world')
const { diggable, nextTarget } = require('../errands/blocks')
const { mayBreak, protectZones } = require('../errands/protect')
const { exposed } = require('../world')

const surface = (extra = {}) => ({ how: 'surface', targets: new Set(['dirt', 'grass_block', 'sand']), dug: new Set(), startY: 65, ...extra })

beforeEach(() => {
  steve.errand = surface()
})

test('surface: only the top layer, never the block under one he just dug', () => {
  const w = fakeWorld().ground()
  protectZones([]) // look for builds in this world
  w.set(0, 63, 0, 'dirt')
  const e = surface()
  assert.equal(diggable(new Vec3(0, 64, 0), e), true)
  assert.equal(diggable(new Vec3(0, 63, 0), e), false, 'buried under grass')
  w.set(0, 64, 0, 'air')
  e.dug.add(new Vec3(0, 64, 0).toString())
  assert.equal(diggable(new Vec3(0, 63, 0), e), false, 'that would make a pit')
})

test('face: the outside of a hill open to the sky, not below where he started', () => {
  const w = fakeWorld().ground()
  protectZones([]) // look for builds in this world
  for (let y = 65; y <= 68; y++) w.set(3, y, 0, 'sand') // a little cliff face
  w.set(3, 69, 1, 'sand') // overhang over the air at (3, 66, 1)
  const e = surface({ how: 'face', startY: 66 })
  assert.equal(diggable(new Vec3(3, 67, 0), e), true, 'open air beside it, up to the sky')
  assert.equal(diggable(new Vec3(3, 65, 0), e), false, 'lower than where he started')
})

test('he only breaks natural blocks or what he came for, and nothing by a build', () => {
  const w = fakeWorld().ground()
  protectZones([]) // look for builds in this world
  steve.errand = surface()
  assert.equal(mayBreak(w.bot.blockAt(new Vec3(0, 64, 0))), true)
  w.set(1, 65, 1, 'oak_log')
  assert.equal(mayBreak(w.bot.blockAt(new Vec3(1, 65, 1))), false, 'logs only on a tree errand')
  w.set(10, 65, 10, 'cobblestone')
  protectZones([])
  assert.equal(mayBreak(w.bot.blockAt(new Vec3(10, 64, 10))), false, 'right under a built block')
  assert.equal(mayBreak(w.bot.blockAt(new Vec3(14, 64, 10))), true, 'far enough away')
  w.set(0, 66, 0, 'oak_leaves', { persistent: true })
  assert.equal(mayBreak(w.bot.blockAt(new Vec3(0, 66, 0))), false, 'leaves a player placed')
})

test('only blocks players could see count as exposed (no x-ray hints)', () => {
  const w = fakeWorld().ground()
  protectZones([]) // look for builds in this world
  for (const [x, y, z] of [[0, 63, 0], [1, 63, 0], [-1, 63, 0], [0, 63, 1], [0, 63, -1], [0, 62, 0]]) w.set(x, y, z, 'dirt')
  assert.equal(exposed(new Vec3(0, 64, 0)), true)
  assert.equal(exposed(new Vec3(0, 63, 0)), false)
})

test('the nearest block he may dig, staying out of protected areas', () => {
  fakeWorld({ at: new Vec3(0, 65, 0) }).ground(6)
  protectZones([{ x: 0, y: 64, z: 0, r: 3 }])
  const pos = nextTarget(surface(), new Set())
  assert.ok(pos)
  assert.ok(pos.distanceTo(new Vec3(0, 64, 0)) > 3, `${pos} is outside the protected area`)
})
