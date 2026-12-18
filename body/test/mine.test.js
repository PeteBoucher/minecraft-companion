const { test } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { fakeWorld } = require('./fake-world')
const { branchFloors, corridorStart, further, roomAlong, branchSites, branchStep, clearWay, groundNear, mineFor, minePath, nextStep, openings, oreBeside, rightOf, roomCells, unsafe } = require('../errands/mine')
const { inSpawnArea } = require('../errands/protect')

// Solid stone from y 40 to 64, grass on top; he stands at 0, 65, 0.
function underground () {
  const w = fakeWorld()
  for (let x = -3; x <= 8; x++) for (let z = -3; z <= 3; z++) for (let y = 40; y <= 64; y++) w.set(x, y, z, y === 64 ? 'grass_block' : 'stone')
  return w
}

test('a step down: three cells to dig ahead, top first, and the floor he lands on', () => {
  const step = nextStep(new Vec3(0, 65, 0), 'east')
  assert.deepEqual(step.cells.map(String), ['(1, 66, 0)', '(1, 65, 0)', '(1, 64, 0)'])
  assert.equal(String(step.floor), '(1, 63, 0)')
  assert.equal(String(step.feet), '(1, 64, 0)')
})

test('solid stone all round is safe', () => {
  underground()
  assert.equal(unsafe(nextStep(new Vec3(2, 60, 0), 'east')), null)
})

const holes = (step, ...rest) => openings(step, ...rest).map((h) => `${h.why} ${h.at} from ${h.from}`)

test('water or lava beside a cell he would open: sealed against that cell first', () => {
  const w = underground()
  w.set(3, 59, 1, 'water') // beside the new feet cell of the next step
  w.set(3, 61, -1, 'lava') // beside the top cell
  const step = nextStep(new Vec3(2, 60, 0), 'east')
  assert.equal(unsafe(step), null) // he can dig it...
  assert.deepEqual(holes(step).sort(), ['lava (3, 61, -1) from (3, 61, 0)', 'water (3, 59, 1) from (3, 59, 0)']) // ...once these are sealed
})

test('no floor to land on is a drop: filled from the cell above it', () => {
  const w = underground()
  w.set(3, 58, 0, 'air')
  assert.deepEqual(holes(nextStep(new Vec3(2, 60, 0), 'east')), ['drop (3, 58, 0) from (3, 59, 0)'])
})

test('a cave in the step itself stops him; under it, the floor is filled', () => {
  const w = underground()
  w.set(3, 58, 0, 'cave_air') // under the step
  assert.deepEqual(holes(nextStep(new Vec3(2, 60, 0), 'east')), ['cave (3, 58, 0) from (3, 59, 0)'])
  w.set(3, 58, 0, 'stone').set(3, 60, 0, 'cave_air') // the cell itself
  assert.equal(unsafe(nextStep(new Vec3(2, 60, 0), 'east'), () => false, undefined, () => false), 'cave')
})

test('along the tunnel: two cells, head and feet, on the same level', () => {
  const step = nextStep(new Vec3(0, 16, 0), 'north', false)
  assert.deepEqual(step.cells.map(String), ['(0, 17, -1)', '(0, 16, -1)'])
  assert.equal(String(step.feet), '(0, 16, -1)')
  assert.equal(String(step.floor), '(0, 15, -1)')
})

const noSky = () => false

test('the stairs behind him (open, where he stands) are not a cave', () => {
  const w = underground()
  for (const y of [60, 61, 62]) w.set(2, y, 0, 'air') // his own step
  const ours = (p) => p.x === 2 && p.z === 0
  assert.deepEqual(holes(nextStep(new Vec3(2, 60, 0), 'east'), ours, undefined, noSky), [])
})

test('a cave opening beside the step (plain air) is sealed', () => {
  const w = underground()
  w.set(3, 60, 1, 'air') // beside the head cell
  assert.deepEqual(holes(nextStep(new Vec3(2, 60, 0), 'east'), () => false, undefined, noSky), ['cave (3, 60, 1) from (3, 60, 0)'])
})

test('a torch on the wall beside the step is not a cave', () => {
  const w = underground()
  w.set(3, 60, 1, 'wall_torch')
  assert.deepEqual(holes(nextStep(new Vec3(2, 60, 0), 'east'), () => false, undefined, noSky), [])
})

test('open sky beside the first steps is not a cave', () => {
  underground()
  const step = nextStep(new Vec3(0, 65, 0), 'east') // the top cells are above the grass
  assert.deepEqual(holes(step, () => false, undefined, () => true), [])
  assert.equal(unsafe(step, () => false, undefined, () => true), null)
})

test('a tree in the way he faces: he digs the next clear way', () => {
  const w = underground()
  w.set(0, 65, -1, 'oak_log') // north, at head height of the first step
  assert.equal(clearWay(new Vec3(0, 65, 0), 'north'), 'east')
  assert.equal(clearWay(new Vec3(0, 65, 0), 'south'), 'south')
})

test('on leaves he starts from the nearest bare ground instead', () => {
  const w = underground()
  const here = new Vec3(0, 68, 0)
  w.set(0, 67, 0, 'spruce_leaves').set(0, 66, 0, 'spruce_leaves').set(0, 65, 0, 'spruce_log')
  const notBuilt = () => false
  const spot = groundNear(here, undefined, notBuilt)
  assert.equal(spot.y, 65) // on the grass, a block from the tree
  assert.equal(Math.abs(spot.x) + Math.abs(spot.z), 1)
  assert.equal(String(groundNear(new Vec3(2, 65, 0), undefined, notBuilt)), '(2, 65, 0)') // already on the ground
})

test('the spawn area: 16 blocks either way of the world spawn, as the server counts it', () => {
  const spawn = new Vec3(-112, 79, -720)
  assert.equal(inSpawnArea(new Vec3(-123, 71, -724), spawn, 16), true) // where his mine kept being undone
  assert.equal(inSpawnArea(new Vec3(-57, 69, -708), spawn, 16), false) // where one worked
  assert.equal(inSpawnArea(new Vec3(-128, 60, -736), spawn, 16), true)
  assert.equal(inSpawnArea(new Vec3(-129, 60, -720), spawn, 16), false)
  assert.equal(inSpawnArea(new Vec3(-112, 60, -720), spawn, 0), false) // turned off
})

test('ore in the walls and roof of his step is taken, but not his floor or the step behind', () => {
  const w = underground()
  const step = nextStep(new Vec3(2, 60, 0), 'east') // cells (3, 61..59, 0), he stands at (3, 59, 0)
  w.set(3, 60, 1, 'iron_ore') // the wall beside his head
  w.set(3, 62, 0, 'coal_ore') // the roof
  w.set(3, 58, 0, 'iron_ore') // his floor: the stairs
  w.set(2, 59, 0, 'iron_ore') // the step behind's floor
  w.set(3, 59, -1, 'copper_ore').set(3, 59, -2, 'lava') // lava behind it
  assert.deepEqual(oreBeside(step, 'east').map((b) => `${b.name} ${b.position}`).sort(),
    ['coal_ore (3, 62, 0)', 'iron_ore (3, 60, 1)'])
})

test('in the tunnel the step behind is open tunnel, not stairs: ore beside it is taken', () => {
  const w = underground()
  const step = nextStep(new Vec3(0, 47, -1), 'north', false) // cells (0, 48..47, -2), he stands at (0, 47, -2)
  w.set(1, 47, -2, 'coal_ore') // the wall
  w.set(0, 46, -2, 'iron_ore') // under his feet: takeFloorOre gets it once he's past
  w.set(0, 47, -1, 'air')
  assert.deepEqual(oreBeside(step, 'north', undefined, false).map((b) => b.name), ['coal_ore'])
})

test('the way down an old mine: stairs to the bottom\'s level, then the tunnel', () => {
  const path = minePath({ start: [0, 50, 0], way: 'north', bottom: [0, 47, -5] })
  assert.deepEqual(path.map(String), ['(0, 49, -1)', '(0, 48, -2)', '(0, 47, -3)', '(0, 47, -4)', '(0, 47, -5)'])
  assert.equal(minePath({ start: [0, 50, 0], way: 'north', bottom: [3, 47, -5] }), null) // not on its line
})

test('he goes back to his nearest mine for that level, or one right here when asked for "here"', () => {
  const mines = [
    { start: [100, 70, 0], way: 'east', y: 40, bottom: [110, 60, 0] },
    { start: [20, 70, 0], way: 'east', y: 40, bottom: [30, 60, 0] },
    { start: [2, 70, 0], way: 'east', y: 16, bottom: [12, 60, 0] }, // iron: another level
    { start: [500, 70, 0], way: 'east', y: 40, bottom: [510, 60, 0] } // too far
  ]
  const here = new Vec3(0, 70, 0)
  assert.deepEqual(mineFor({ item: 'coal' }, 40, here, mines).start, [20, 70, 0])
  assert.equal(mineFor({ item: 'coal', here: true }, 40, here, mines), null) // a new one here
  assert.deepEqual(mineFor({ item: 'coal', here: true }, 40, new Vec3(21, 70, 1), mines).start, [20, 70, 0]) // standing at it
  assert.deepEqual(mineFor({ item: 'raw_iron' }, 16, here, mines).start, [2, 70, 0])
  assert.equal(mineFor({ item: 'raw_iron' }, 16, here, [{ ...mines[2], ended: 'spawn' }]), null) // ran into the spawn area
})

test('walking down an old mine he looks through his old ore holes for the rest of the vein', () => {
  const w = underground()
  const step = nextStep(new Vec3(2, 60, 0), 'east') // cells (3, 61..59, 0)
  w.set(3, 60, 1, 'air') // coal he took last time
  w.set(3, 60, 2, 'coal_ore') // the vein behind it
  assert.deepEqual(oreBeside(step, 'east').map((b) => b.name), []) // without knowing the hole is his
  const own = (p) => String(p) === '(3, 60, 1)'
  assert.deepEqual(oreBeside(step, 'east', undefined, true, own).map((b) => `${b.name} ${b.position}`), ['coal_ore (3, 60, 2)'])
})

test('his mine room: beside where he stands and the step ahead, on the right going in (torches go left)', () => {
  assert.equal(String(rightOf('north')), '(1, 0, 0)')
  assert.equal(String(rightOf('east')), '(0, 0, 1)')
  const cells = roomCells(new Vec3(0, 50, 0), 'north', rightOf('north'))
  assert.deepEqual(cells.map(String), ['(1, 51, 0)', '(1, 50, 0)', '(1, 51, -1)', '(1, 50, -1)'])
})

test('digging the room: a gap under where a chest goes is filled; caves beside it sealed', () => {
  const w = underground()
  const feet = new Vec3(2, 50, 0)
  for (const y of [50, 51, 52]) w.set(2, y, 0, 'air') // where he stands, on the stairs
  w.set(2, 49, 1, 'air') // under the first chest
  w.set(4, 50, 1, 'cave_air') // beyond the second
  const room = { cells: roomCells(feet, 'east', rightOf('east')), floor: null }
  const ours = (p) => p.x === 2 && p.z === 0
  assert.equal(unsafe(room, ours, undefined, noSky), null)
  assert.deepEqual(holes(room, ours, undefined, noSky).sort(), ['cave (2, 49, 1) from (2, 50, 1)', 'cave (4, 50, 1) from (3, 50, 1)'])
})

test('a new mine doesn\'t head for the spawn area, where the server undoes his digging', () => {
  underground()
  const spawn = (p) => p.x >= 20 // the spawn area starts 20 blocks east
  assert.equal(clearWay(new Vec3(0, 65, 0), 'east', undefined, 30, spawn), 'north')
  assert.equal(clearWay(new Vec3(0, 65, 0), 'east', undefined, 10, spawn), 'east') // not that far down
})

test('branches: both sides every 6 blocks along the corridor, up one side and down the other halfway between', () => {
  const at = (t) => branchSites(t).map((b) => `${b.side}${b.level}`).join(' ')
  assert.equal(at(0), '') // the foot of the stairs
  assert.equal(at(1), '')
  assert.equal(at(3), 'L3 R-3')
  assert.equal(at(6), 'L0 R0')
  assert.equal(at(9), 'L-3 R3') // swapped: the levels above and below get branches on both sides
  assert.equal(at(12), 'L0 R0')
  assert.equal(at(15), 'L3 R-3')
})

test('end-on, each side is the offset layout: 5 rock between branches on a level, levels 3 apart and shifted by 3', () => {
  const left = new Map() // level -> corridor positions of left branches
  for (let t = 1; t <= 36; t++) for (const b of branchSites(t)) if (b.side === 'L') left.set(b.level, [...(left.get(b.level) || []), t])
  assert.deepEqual(left.get(0), [6, 12, 18, 24, 30, 36])
  assert.deepEqual(left.get(3), [3, 15, 27])
  assert.deepEqual(left.get(-3), [9, 21, 33])
})

test('a branch to the level above climbs 3 steps (room to jump over his head), then runs level', () => {
  const feet = new Vec3(0, 16, 0)
  const up = branchStep(feet, 'west', 0, 3)
  assert.deepEqual(up.cells.map(String), ['(0, 18, 0)', '(-1, 18, 0)', '(-1, 17, 0)'])
  assert.equal(String(up.feet), '(-1, 17, 0)')
  assert.equal(String(up.floor), '(-1, 16, 0)')
  let p = feet
  for (let i = 0; i < 5; i++) p = branchStep(p, 'west', i, 3).feet
  assert.equal(String(p), '(-5, 19, 0)')
  p = feet
  for (let i = 0; i < 5; i++) p = branchStep(p, 'east', i, -3).feet
  assert.equal(String(p), '(5, 13, 0)')
})

test('his room goes between two branches, never across the way into one', () => {
  for (let t = 1; t <= 30; t++) {
    const at = roomAlong(t)
    assert.ok(at <= t && t - at <= 2, `t ${t}: room at ${at}`)
    for (const cell of [at, at + 1]) assert.deepEqual(branchSites(cell), [], `t ${t}: room cell ${cell} is a branch's place`)
  }
  assert.equal(roomAlong(0), 0) // the foot of the stairs
})

test('the corridor starts at the foot of the stairs, worked out the same on every visit', () => {
  // A saved mine (start -147, 70, -714 north to y 16) had its branches keyed from the foot at z -768.
  assert.equal(String(corridorStart(new Vec3(-147, 70, -714), 'north', 16)), '(-147, 16, -768)')
  assert.equal(String(corridorStart(new Vec3(0, 50, 0), 'east', 47)), '(3, 47, 0)')
  // The foot is on his path, and the corridor's first cell 1 along from it.
  const path = minePath({ start: [0, 50, 0], way: 'east', bottom: [6, 47, 0] })
  assert.ok(path.some((p) => p.equals(corridorStart(new Vec3(0, 50, 0), 'east', 47))))
})

test('a visit that stops short keeps the bottom of the mine where it went before', () => {
  const start = new Vec3(0, 50, 0)
  const before = new Vec3(20, 40, 0)
  assert.equal(further(start, 'east', before, new Vec3(14, 40, 0)), before) // 8 branches dug: walked no further
  assert.equal(String(further(start, 'east', before, new Vec3(25, 40, 0))), '(25, 40, 0)') // dug further
  assert.equal(further(start, 'east', before, undefined), before) // stopped on his first step down
  assert.equal(String(further(start, 'north', null, new Vec3(0, 45, -5))), '(0, 45, -5)') // a new mine
})

test('a long mine dug over many visits is still his: stairs to the limit and a long corridor', () => {
  const path = minePath({ start: [0, 200, 0], way: 'south', bottom: [0, 40, 600] })
  assert.equal(path.length, 600)
  assert.equal(String(path[159]), '(0, 40, 160)') // the foot of the stairs
  assert.equal(minePath({ start: [0, 200, 0], way: 'south', bottom: [0, 39, 161] }), null) // stairs past the limit
  assert.equal(minePath({ start: [0, 50, 0], way: 'south', bottom: [0, 45, 3] }), null) // behind the foot
})

test("the floors protected ahead in a branch follow its steps up or down", () => {
  // A branch east from (0, 40, 0) climbing to the level above: after its first step, the next two climb.
  const first = branchStep(new Vec3(0, 40, 0), 'east', 0, 3)
  assert.deepEqual(branchFloors(first.feet, 'east', 1, 3).map(String), ['(2, 41, 0)', '(3, 42, 0)', '(4, 42, 0)', '(5, 42, 0)'])
  // Dropping: floors 2 below the feet on the way down, then level.
  const down = branchStep(new Vec3(0, 40, 0), 'east', 0, -3)
  assert.deepEqual(branchFloors(down.feet, 'east', 1, -3).map(String), ['(2, 37, 0)', '(3, 36, 0)', '(4, 36, 0)', '(5, 36, 0)'])
  // Near its end: only the steps it has left.
  assert.equal(branchFloors(new Vec3(14, 40, 0), 'east', 14, 0).length, 2)
})
