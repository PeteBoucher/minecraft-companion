// Small helpers for async code.

function withTimeout (promise, ms) {
  let timer
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), ms) })])
    .finally(() => clearTimeout(timer))
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

module.exports = { sleep, withTimeout }
