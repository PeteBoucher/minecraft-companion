const { test } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { fakeWorld } = require('./fake-world')
const { behind, columnsOf, facing, footing, offTheEdge, pillarFor, planBridge, planWall, tallWall, toCells, withWalls } = require('../errands/build')

const at = (cells) => cells.map((c) => `${c.x},${c.y},${c.z}`)
const start = new Vec3(0.5, 65, 0.5) // a player standing on the ground at 0, 0

test('which way a player faces, to the nearest compass point', () => {
  assert.equal(facing(0), 'north')
  assert.equal(facing(Math.PI), 'south')
  assert.equal(facing(Math.PI / 2), 'west')
  assert.equal(facing(-Math.PI / 2), 'east')
  assert.equal(facing(-Math.PI / 2 + 0.3), 'east', 'roughly east is east')
})

test('a wall on flat ground starts just in front of the player', () => {
  fakeWorld().ground()
  const { cells, blocked } = planWall(start, 'east', 3, 2)
  assert.deepEqual(at(cells), ['1,65,0', '1,66,0', '2,65,0', '2,66,0', '3,65,0', '3,66,0'])
  assert.equal(blocked, 0)
})

test('it follows the ground up a step and down into a dip', () => {
  const w = fakeWorld().ground()
  w.set(2, 65, 0, 'dirt') // a step up
  w.set(3, 65, 0, 'dirt')
  w.set(4, 64, 0, 'air') // a dip
  w.set(4, 63, 0, 'dirt')
  const { cells } = planWall(start, 'east', 4, 1)
  assert.deepEqual(at(cells), ['1,65,0', '2,66,0', '3,66,0', '4,64,0'])
})

test('it never builds into anything: a tree trunk is left out and counted', () => {
  const w = fakeWorld().ground()
  w.set(2, 65, 0, 'oak_log').set(2, 66, 0, 'oak_log').set(2, 67, 0, 'oak_log').set(2, 68, 0, 'oak_log')
  w.set(3, 65, 0, 'short_grass') // grass and flowers get flattened
  const { cells, blocked } = planWall(start, 'east', 3, 2)
  assert.deepEqual(at(cells), ['1,65,0', '1,66,0', '3,65,0', '3,66,0'])
  assert.equal(blocked, 2)
})

test('north is -z', () => {
  fakeWorld().ground()
  assert.deepEqual(at(planWall(start, 'north', 2, 1).cells), ['0,65,-1', '0,65,-2'])
})

test('a chest in the way is not a step to build on', () => {
  const w = fakeWorld().ground()
  w.set(2, 65, 0, 'chest')
  const { cells, blocked } = planWall(start, 'east', 3, 1)
  assert.deepEqual(at(cells), ['1,65,0', '3,65,0'])
  assert.equal(blocked, 1)
})

// A river: water from x 1 to x 5 at y 64 (the ground's level), riverbed below; land again at x 6.
function river (w, { from = 1, to = 5 } = {}) {
  for (let x = from; x <= to; x++) for (let z = -2; z <= 2; z++) w.set(x, 64, z, 'water').set(x, 63, z, 'sand')
  return w
}

test('a bridge goes over the water, level with the bank, to the other side', () => {
  river(fakeWorld().ground())
  const { cells, error } = planBridge(start, 'east')
  assert.equal(error, undefined)
  assert.deepEqual(at(cells), ['1,64,0', '2,64,0', '3,64,0', '4,64,0', '5,64,0'], 'from the near end out')
})

test('over a ravine it ends at a shore one block lower', () => {
  const w = fakeWorld().ground()
  for (let x = 1; x <= 3; x++) for (let y = 55; y <= 64; y++) w.set(x, y, 0, 'air') // the drop
  w.set(4, 64, 0, 'air').set(4, 63, 0, 'dirt') // the far side is a step lower
  const { cells } = planBridge(start, 'east')
  assert.deepEqual(at(cells), ['1,64,0', '2,64,0', '3,64,0'])
})

test('not at an edge, over lava, or no ground within reach: no bridge', () => {
  fakeWorld().ground()
  assert.match(planBridge(start, 'east').error, /no gap just ahead/)
  const w = river(fakeWorld().ground())
  w.set(3, 63, 0, 'lava')
  assert.match(planBridge(start, 'east').error, /lava/)
  river(fakeWorld().ground(), { to: 40 })
  assert.match(planBridge(start, 'east').error, /doesn't come back up to this height within 32/)
})

test('off the bridge means below the deck and in the water or over the gap, not a lower bank', () => {
  const w = fakeWorld().ground()
  const cells = [new Vec3(1, 64, 0), new Vec3(2, 64, 0)]
  w.bot.entity = { position: new Vec3(0.5, 64, -1.5), isInWater: false } // a block lower, beside the line
  assert.equal(offTheEdge(cells, 64), false)
  w.bot.entity = { position: new Vec3(2.5, 63, 0.5), isInWater: false } // down in the gap
  assert.equal(offTheEdge(cells, 64), true)
  w.bot.entity = { position: new Vec3(0.5, 63.2, 3.5), isInWater: true } // swept off into the river
  assert.equal(offTheEdge(cells, 64), true)
  w.bot.entity = { position: new Vec3(1.5, 65, 0.5), isInWater: false } // on the deck
  assert.equal(offTheEdge(cells, 64), false)
})

test('standing a block back from the edge, the bank is skipped and a step down is decked over', () => {
  // Playtest: a block of bank, a step down, then the drop; "no gap ahead".
  const w = fakeWorld().ground()
  for (let x = 2; x <= 6; x++) for (let y = 55; y <= 64; y++) w.set(x, y, 0, 'air')
  w.set(2, 63, 0, 'dirt') // the step down at x 2
  w.set(7, 64, 0, 'grass_block') // the far side, level
  const { cells, error } = planBridge(start, 'east')
  assert.equal(error, undefined)
  assert.deepEqual(at(cells), ['2,64,0', '3,64,0', '4,64,0', '5,64,0', '6,64,0'])
})

test('each bridge block goes against the one behind it, the first against the bank', () => {
  const w = river(fakeWorld().ground())
  const cells = planBridge(start, 'east').cells
  assert.deepEqual(at([behind(cells[0], cells)]), ['0,64,0'], 'the bank')
  assert.equal(behind(cells[1], cells), null, 'nothing to stand on yet')
  w.set(1, 64, 0, 'cobblestone') // the first one placed
  assert.deepEqual(at([behind(cells[1], cells)]), ['1,64,0'])
})

test('a walled bridge goes slice by slice: the middle, its two sides, then a wall on each', () => {
  river(fakeWorld().ground())
  const plain = planBridge(start, 'east').cells
  const cells = withWalls(plain, 'east')
  assert.equal(cells.length, 25, '5 slices of 5')
  assert.deepEqual(cells.slice(0, 5), [[1, 64, 0, null, 'deck'], [1, 64, 1, null, 'side'], [1, 64, -1, null, 'side'],
    [1, 65, 1, null, 'wall'], [1, 65, -1, null, 'wall']])
})

test('bank at a side of the bridge is left as it is, with the wall on top of it', () => {
  const w = river(fakeWorld().ground())
  w.set(1, 64, 1, 'dirt') // the bank juts out beside the first slice
  const cells = withWalls(planBridge(start, 'east').cells, 'east')
  assert.deepEqual(cells.slice(0, 4), [[1, 64, 0, null, 'deck'], [1, 64, -1, null, 'side'], [1, 65, 1, null, 'wall'],
    [1, 65, -1, null, 'wall']])
})

test('he stands behind a deck block, and in the middle of the slice for its sides and walls', () => {
  const w = river(fakeWorld().ground())
  const cells = toCells(withWalls(planBridge(start, 'east').cells, 'east'), 'cobblestone')
  const centers = cells.filter((c) => c.role === 'deck')
  const [deck, side, , wall] = cells
  assert.deepEqual(spot(footing(deck, centers)), ['0,64,0', '0,64,0'], 'the bank')
  assert.deepEqual(footing(side, centers), {}, 'the middle is not there yet')
  w.set(1, 64, 0, 'cobblestone')
  assert.deepEqual(spot(footing(side, centers)), ['1,64,0', '1,64,0'])
  assert.deepEqual(footing(wall, centers), {}, 'its side is not there yet')
  w.set(1, 64, 1, 'cobblestone')
  assert.deepEqual(spot(footing(wall, centers)), ['1,64,0', '1,64,1'])
  assert.equal(wall.item, 'cobblestone', 'the brain fills in the wall block')
})

function spot ({ stand, ref }) { return [stand, ref].map((p) => `${p.x},${p.y},${p.z}`) }

test('a hollow roofed over (under a path, a cave) is no gap to bridge', () => {
  // Playtest: a hollow under a dirt path behind the player; he built into it with no room to stand.
  const w = fakeWorld().ground()
  for (let x = 2; x <= 5; x++) for (let y = 62; y <= 64; y++) w.set(x, y, 0, 'air')
  for (let x = 1; x <= 8; x++) w.set(x, 65, 0, 'dirt').set(x, 66, 0, 'dirt_path') // the ground goes on above it
  assert.match(planBridge(start, 'east').error, /no gap just ahead/)
})

test('kelp up to the surface or a lily pad on it is still river, not the far bank', () => {
  // Review: kelp reaching the surface 4 blocks out ended the bridge there, over open water.
  const w = river(fakeWorld().ground())
  w.set(4, 64, 0, 'kelp').set(4, 63, 0, 'kelp_plant')
  w.set(2, 65, 0, 'lily_pad') // floating above the water: no roof
  const { cells, error } = planBridge(start, 'east')
  assert.equal(error, undefined)
  assert.deepEqual(at(cells), ['1,64,0', '2,64,0', '3,64,0', '4,64,0', '5,64,0'])
})

test('a wall 8 high: rows 1 and 2 from the ground, the rest from on top, up a pillar where they stood', () => {
  fakeWorld().ground()
  const { cells, length, cut, climb } = tallWall(start, 'east', 5, 8)
  assert.equal(cells.length, 40)
  assert.equal(length, 5)
  assert.equal(cut, null)
  assert.equal(cells.filter((c) => c.high).length, 30, 'rows 3 to 8')
  assert.equal(climb, 7, 'his feet level with the top row')
})

test('a tall wall stops where the ground steps more than 1: on top he could not walk on', () => {
  const w = fakeWorld().ground()
  w.set(3, 65, 0, 'dirt') // a step of 1: fine
  w.set(4, 65, 0, 'dirt').set(4, 66, 0, 'dirt').set(5, 65, 0, 'dirt').set(5, 66, 0, 'dirt') // then 1 more: fine
  w.set(6, 65, 0, 'dirt').set(6, 66, 0, 'dirt').set(6, 67, 0, 'dirt').set(6, 68, 0, 'dirt') // then 2: not
  const { length, cut } = tallWall(start, 'east', 8, 4)
  assert.equal(length, 5)
  assert.equal(cut, 'steps')
  assert.equal(tallWall(start, 'east', 8, 2).length, 8, 'a low wall just follows the ground')
})

test('a tall wall stops before something in the way, rather than leaving a gap to walk over', () => {
  const w = fakeWorld().ground()
  w.set(3, 67, 0, 'oak_leaves')
  const { length, cut, cells } = tallWall(start, 'east', 6, 4)
  assert.deepEqual([length, cut, cells.length], [2, 'in_the_way', 8])
})

test('his pillar goes where the wall starts, or at the far end if that is taken', () => {
  const w = fakeWorld().ground()
  const { cells } = tallWall(start, 'east', 4, 5)
  const plan = pillarFor(cells, 5)
  assert.deepEqual(at([plan.spot]), ['0,65,0'])
  assert.deepEqual(plan.columns.map((c) => c.x), [1, 2, 3, 4])
  for (let y = 65; y < 72; y++) w.set(0, y, 0, 'stone') // an earlier part of the wall
  const far = pillarFor(cells, 5)
  assert.deepEqual(at([far.spot]), ['5,65,0'])
  assert.deepEqual(far.columns.map((c) => c.x), [4, 3, 2, 1], 'walked from that end')
})

test('the pillar goes at an end of the wall, whatever order its cells come in', () => {
  // A wall built in parts (row 3 all along, then row 4 part way), reversed for taking down: the columns
  // came out 3, 2, 1, 5, 4, and the pillar spot was inside the wall.
  fakeWorld().ground()
  const { cells } = tallWall(start, 'east', 5, 4)
  const parts = [...cells.filter((c) => c.y === 67), ...cells.filter((c) => c.y !== 67)].reverse()
  const plan = pillarFor(parts, 4)
  assert.ok(['0,65,0', '6,65,0'].includes(at([plan.spot])[0]), `at an end, not ${plan.spot}`)
  const xs = plan.columns.map((c) => c.x)
  assert.ok(xs.join() === '1,2,3,4,5' || xs.join() === '5,4,3,2,1', `in order along the wall: ${xs}`)
})

test('a wall in columns, each from its bottom row', () => {
  const w = fakeWorld().ground()
  w.set(2, 65, 0, 'dirt')
  const columns = columnsOf(tallWall(start, 'east', 2, 3).cells)
  assert.deepEqual(columns.map((c) => [c.x, c.base, c.rows.size]), [[1, 65, 3], [2, 66, 3]])
})
