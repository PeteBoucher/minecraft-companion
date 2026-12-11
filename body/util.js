// Small helpers for timing.

function withTimeout (promise, ms) {
  let timer
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), ms) })])
    .finally(() => clearTimeout(timer))
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

// fn, but at most once every `ms` (for physicsTick, which fires 20 times a second).
function every (ms, fn) {
  let last = 0
  return (...args) => {
    const now = Date.now()
    if (now - last < ms) return
    last = now
    return fn(...args)
  }
}

module.exports = { every, sleep, withTimeout }
