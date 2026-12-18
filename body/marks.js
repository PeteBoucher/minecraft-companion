// Steve's own marks on the world: the holes he dug for ore, the torches he put up and the blocks he
// sealed his mines with. Kept in a
// file so they last across restarts. His holes don't make the ore beside them "seen" (on the next
// errand too: an old shaft is still his own), and his torches don't protect what's near them
// (torches players put up do: that's their mine). His seals don't either, and he may dig them out
// again (they're cobblestone, which otherwise means "a player built this"). The chests of his mine
// rooms don't protect the rock round them either, but nothing ever breaks them.

const fs = require('fs')
const path = require('path')

const MAX = 5000 // of each; the oldest go first
const marks = { dug: new Set(), torches: new Set(), sealed: new Set(), chests: new Set() }
let file = null // not kept until loadMarks (tests keep them in memory)

function loadMarks (where = path.join(__dirname, '..', 'data', 'marks.json')) {
  file = where
  try {
    const saved = JSON.parse(fs.readFileSync(file, 'utf8'))
    marks.dug = new Set(saved.dug || [])
    marks.torches = new Set(saved.torches || [])
    marks.sealed = new Set(saved.sealed || [])
    marks.chests = new Set(saved.chests || [])
  } catch (err) { /* none yet */ }
}

function mark (set, pos) {
  set.add(pos.toString())
  if (set.size > MAX) set.delete(set.values().next().value)
  if (!file) return
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, JSON.stringify({ dug: [...marks.dug], torches: [...marks.torches], sealed: [...marks.sealed], chests: [...marks.chests] }))
  } catch (err) {
    console.log('[body] could not save marks:', err.message)
  }
}

const markDug = (pos) => mark(marks.dug, pos)
const markTorch = (pos) => mark(marks.torches, pos)
const markSealed = (pos) => mark(marks.sealed, pos)
const markChest = (pos) => mark(marks.chests, pos)

module.exports = { loadMarks, markChest, markDug, markSealed, markTorch, marks }
