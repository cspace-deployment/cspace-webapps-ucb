// Run with Node 22 or later, from this repository's top folder:  node --test pahma/apps/x3dviewer/js_tests/viewer.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadModel } from '../static/x3dviewer/viewer.js'

const PUBLIC = 'https://webapps.cspace.berkeley.edu/pahma/imageserver'
const STAFF = '/pahma/staffimages'
const MODEL = `${STAFF}/blobs/0a1b-model/content`

const x3d = (...urls) => `<?xml version="1.0"?><X3D><Scene>${
  urls.map((url) => `<ImageTexture url='${url}'/>`).join('')}</Scene></X3D>`
const answer = (body, type, status = 200) => new Response(body, { status, headers: { 'content-type': type } })

// Loads the model as the page does. Returns the address X3DOM was given, the model behind it, and what was asked for.
async function load(answers) {
  const asked = []
  const blobs = new Map()
  const inline = { dataset: { model: MODEL, files: STAFF }, setAttribute(name, value) { this[name] = value } }
  await loadModel(inline, {
    fetchImpl: async (url) => {
      asked.push(url)
      if (!answers[url]) throw new TypeError('Failed to fetch')
      return answers[url]()
    },
    createObjectURL: (blob) => {
      const url = `blob:test/${blobs.size}`
      blobs.set(url, blob)
      return url
    }
  })
  return { url: inline.url, asked, text: blobs.has(inline.url) ? await blobs.get(inline.url).text() : null }
}

test('textures come from the staff address, each asked for once', async () => {
  const file = x3d(`${PUBLIC}/blobs/a-1/content`, `${PUBLIC}/blobs/b-2/derivatives/OriginalJpeg/content`,
    `${PUBLIC}/blobs/a-1/content`)
  const { asked, text } = await load({
    [MODEL]: () => answer(file, 'model/x3d+xml'),
    [`${STAFF}/blobs/a-1/content`]: () => answer('jpeg', 'image/jpeg'),
    [`${STAFF}/blobs/b-2/derivatives/OriginalJpeg/content`]: () => answer('png', 'image/png')
  })
  assert.deepEqual(asked, [MODEL, `${STAFF}/blobs/a-1/content`, `${STAFF}/blobs/b-2/derivatives/OriginalJpeg/content`])
  assert.equal(text, x3d('blob:test/0', 'blob:test/1', 'blob:test/0'))
})

test('textures named on the QA server, or on Serena, are found too', async () => {
  for (const host of ['webapps-qa', 'mediaserver']) {
    const { text } = await load({
      [MODEL]: () => answer(x3d(`https://${host}.cspace.berkeley.edu/pahma/imageserver/blobs/a-1/content`), 'text/xml'),
      [`${STAFF}/blobs/a-1/content`]: () => answer('jpeg', 'image/jpeg')
    })
    assert.equal(text, x3d('blob:test/0'))
  }
})

test('a texture that is refused, unavailable or not an image keeps its address', async () => {
  const file = x3d(`${PUBLIC}/blobs/a-1/content`)
  for (const texture of [
    () => answer('no', 'image/svg+xml', 403), () => answer('unavailable', 'image/svg+xml'),
    () => answer('sign in', 'text/html'), undefined
  ]) {
    const { url, text } = await load({
      [MODEL]: () => answer(file, 'model/x3d+xml'), ...(texture && { [`${STAFF}/blobs/a-1/content`]: texture })
    })
    assert.match(url, /^blob:/)
    assert.equal(text, file)
  }
})

test('other addresses in the file are left alone', async () => {
  const file = x3d('https://example.org/pahma/imageserver/blobs/a/content', 'texture.jpg',
    `${PUBLIC}/blobs/../content`, `${PUBLIC}/blobs/a/content/more`, `${PUBLIC}/media/a/content`,
    'https://webapps.cspace.berkeley.edu/bampfa/imageserver/blobs/a/content')
  const { asked, text } = await load({ [MODEL]: () => answer(file, 'model/x3d+xml') })
  assert.deepEqual(asked, [MODEL])
  assert.equal(text, file)
})

test('without a model to read, X3DOM gets its address', async () => {
  for (const model of [
    () => answer('unavailable', 'image/svg+xml'), () => answer(x3d(), 'text/xml', 403), undefined
  ]) {
    assert.equal((await load(model ? { [MODEL]: model } : {})).url, MODEL)
  }
})
