// Steve's own marks on the world: the holes he dug for ore and the torches he put up. Kept in a
// file so they last across restarts. His holes don't make the ore beside them "seen" (on the next
// errand too: an old shaft is still his own), and his torches don't protect what's near them
// (torches players put up do: that's their mine).

const fs = require('fs')
const path = require('path')

const MAX = 5000 // of each; the oldest go first
const marks = { dug: new Set(), torches: new Set() }
let file = null // not kept until loadMarks (tests keep them in memory)

function loadMarks (where = path.join(__dirname, '..', 'data', 'marks.json')) {
  file = where
  try {
    const saved = JSON.parse(fs.readFileSync(file, 'utf8'))
    marks.dug = new Set(saved.dug || [])
    marks.torches = new Set(saved.torches || [])
  } catch (err) { /* none yet */ }
}

function mark (set, pos) {
  set.add(pos.toString())
  if (set.size > MAX) set.delete(set.values().next().value)
  if (!file) return
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, JSON.stringify({ dug: [...marks.dug], torches: [...marks.torches] }))
  } catch (err) {
    console.log('[body] could not save marks:', err.message)
  }
}

const markDug = (pos) => mark(marks.dug, pos)
const markTorch = (pos) => mark(marks.torches, pos)

module.exports = { loadMarks, markDug, markTorch, marks }
