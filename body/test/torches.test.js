const { test } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { fakeWorld } = require('./fake-world')
const { inTheDark, justLit, leftOf, leftWallSpot, lightAt, noteTorch } = require('../errands/torches')
const { diggable } = require('../errands/blocks')
const { markDug, marks } = require('../marks')

const NORTH = 0
const EAST = -Math.PI / 2

test('left of the way he faces', () => {
  assert.deepEqual(leftOf(NORTH), [-1, 0], 'facing north, left is west')
  assert.deepEqual(leftOf(EAST), [0, -1], 'facing east, left is north')
  assert.deepEqual(leftOf(Math.PI), [1, 0], 'facing south, left is east')
})

test('the torch goes on the wall to his left, at head height if there is wall there', () => {
  const w = fakeWorld()
  const feet = new Vec3(0, 20, 0)
  w.set(-1, 21, 0, 'stone').set(-1, 20, 0, 'stone').set(1, 21, 0, 'stone') // a tunnel running north
  const spot = leftWallSpot(feet, NORTH)
  assert.equal(spot.wall.position.toString(), new Vec3(-1, 21, 0).toString())
  assert.deepEqual([spot.face.x, spot.face.z], [1, 0], 'on the side facing into the tunnel')
})

test('in a wide tunnel the torch goes on the left wall a few blocks away', () => {
  const w = fakeWorld()
  w.set(-3, 21, 0, 'stone').set(1, 21, 0, 'stone') // he walks down the middle, the left wall 3 away
  const spot = leftWallSpot(new Vec3(0, 20, 0), NORTH)
  assert.equal(spot.wall.position.toString(), new Vec3(-3, 21, 0).toString())
  w.set(-4, 21, 5, 'stone')
  assert.equal(leftWallSpot(new Vec3(0, 20, 5), NORTH), null, '4 away: out of reach')
})

test('never into ore, and never down by his feet: head height or just above, in stone', () => {
  const w = fakeWorld()
  w.set(-1, 21, 0, 'coal_ore').set(-1, 22, 0, 'stone').set(-1, 20, 0, 'stone')
  const spot = leftWallSpot(new Vec3(0, 20, 0), NORTH)
  assert.equal(spot.wall.position.toString(), new Vec3(-1, 22, 0).toString(), 'above the ore')
  w.set(-1, 22, 0, 'gravel')
  assert.equal(leftWallSpot(new Vec3(0, 20, 0), NORTH), null, 'not at his feet, not in gravel')
})

test('no wall on his left: no torch (never the right-hand wall)', () => {
  const w = fakeWorld()
  w.set(1, 21, 0, 'stone').set(1, 20, 0, 'stone') // wall only on the right going north
  assert.equal(leftWallSpot(new Vec3(0, 20, 0), NORTH), null)
})

test('cave ore: any he could see, but not too far below where he set off', () => {
  const w = fakeWorld()
  for (const y of [40, 60]) {
    w.set(0, y, 0, 'iron_ore').set(1, y, 0, 'stone').set(0, y, 1, 'stone').set(0, y + 1, 0, 'stone').set(0, y - 1, 0, 'stone')
    // the west side is open: a cave wall
  }
  w.set(5, 60, 5, 'iron_ore')
  for (const [dx, dy, dz] of [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]) w.set(5 + dx, 60 + dy, 5 + dz, 'stone')
  const e = { how: 'cave', startY: 70, dug: new Set() }
  assert.equal(diggable(new Vec3(0, 60, 0), e), true, 'on a cave wall, 10 below')
  assert.equal(diggable(new Vec3(0, 40, 0), e), false, '30 below: too deep')
  assert.equal(diggable(new Vec3(5, 60, 5), e), false, 'buried: no x-ray')
})

test('cave ore uncovered by ore he dug himself is left: no following a vein into the ground', () => {
  const w = fakeWorld()
  w.set(0, 60, 0, 'coal_ore')
  for (const [dx, dy, dz] of [[1, 0, 0], [-1, 0, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]) w.set(dx, 60 + dy, dz, 'stone')
  // the block above was coal he dug (on this errand or an earlier one): air now, but his own hole
  const e = { how: 'cave', startY: 70, dug: new Set() }
  markDug(new Vec3(0, 61, 0))
  assert.equal(diggable(new Vec3(0, 60, 0), e), false)
  marks.dug.clear()
  assert.equal(diggable(new Vec3(0, 60, 0), e), true, 'the same air, open before he came: fine')
})

test('the light decides where a torch is needed: not near a torch or lava, nor under the sky', () => {
  const roof = (w) => { for (let x = -15; x <= 15; x++) for (let z = -15; z <= 15; z++) w.set(x, 23, z, 'stone') }
  let w = fakeWorld({ at: new Vec3(0, 20, 0) })
  roof(w)
  assert.equal(inTheDark(), true, 'pitch dark')
  w.set(-1, 21, 8, 'wall_torch') // 9 blocks back: light 5 at his head
  assert.equal(lightAt(new Vec3(0, 21, 0)), 5)
  assert.equal(inTheDark(), false)
  w.set(-1, 21, 8, 'air').set(-1, 21, 11, 'wall_torch') // 12 back: 2, fading
  assert.equal(inTheDark(), true, 'time for the next')
  w.set(3, 19, 4, 'lava') // lava lights the way: no torch
  assert.equal(inTheDark(), false)
  w = fakeWorld({ at: new Vec3(0, 20, 0) })
  assert.equal(inTheDark(), false, 'open to the sky')
})

test('one he has just put up counts even before its light reaches him', () => {
  noteTorch(new Vec3(10, 20, 10), 1000)
  assert.equal(justLit(new Vec3(14, 20, 10), 2000), true)
  assert.equal(justLit(new Vec3(20, 20, 10), 2000), false, 'further on')
  assert.equal(justLit(new Vec3(14, 20, 10), 60_000), false, 'long enough ago for the light to show')
})
