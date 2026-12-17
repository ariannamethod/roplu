// A Worker-compatible assertion. The harness supplies the expected operation ID.
async function check(run) {
  let current = 'first'
  function release(receipt) {
    if (receipt === current) current = null
  }
  release('first')
  if (current !== null) throw Error('First slot held')
  current = run
  release('first')
  release('first')
  if (current !== run) throw Error('Successor lost')
  return current
}
