// Loads a 3D model and its textures for X3DOM, all from the address for signed-in staff.
//
// A model's X3D file names its textures by their full address on the public image server. Some textures aren't public,
// and for the others that server answers with a redirect that a script on this page may not follow, so X3DOM would draw
// the model black. This script gets each texture from the staff address instead, puts it in the model's file, and gives
// X3DOM the result. A texture it can't get keeps its address, and is drawn black as before. If the model itself can't
// be read here, X3DOM gets its address and tries by itself.
//
// Notes on X3DOM 1.7.2: an Inline can be given its url after X3DOM has started, and it uses a blob: address as it is.
// The blob: addresses last as long as the page, which shows one model.

const TEXTURE = /https?:\/\/[a-z0-9-]+\.cspace\.berkeley\.edu\/pahma\/imageserver\/(blobs\/[0-9A-Za-z-]+\/(?:derivatives\/\w+\/)?content)(?![\w/?])/g

// The texture as a blob: address, or null. The image server answers a file it won't serve with a picture that says so,
// an SVG; textures are JPEG or PNG.
async function getTexture(url, { fetchImpl, createObjectURL }) {
  try {
    const response = await fetchImpl(url)
    const type = (response.headers.get('content-type') || '').toLowerCase()
    if (!response.ok || !type.startsWith('image/') || type.startsWith('image/svg')) return null
    return createObjectURL(await response.blob())
  } catch {
    return null
  }
}

// The model, with the textures it could get, as a blob: address; or null if there's no model at this address.
export async function getModel(url, files, tools) {
  const response = await tools.fetchImpl(url)
  if (!response.ok) return null
  const text = await response.text()
  if (!/<scene[\s>]/i.test(text)) return null

  const paths = [...new Set([...text.matchAll(TEXTURE)].map((match) => match[1]))]
  const textures = new Map(await Promise.all(
    paths.map(async (path) => [path, await getTexture(`${files}/${path}`, tools)])))
  const model = text.replace(TEXTURE, (address, path) => textures.get(path) || address)
  return tools.createObjectURL(new Blob([model], { type: 'model/x3d+xml' }))
}

export async function loadModel(inline, tools = {
  fetchImpl: (url) => fetch(url),
  createObjectURL: (blob) => URL.createObjectURL(blob)
}) {
  const { model, files } = inline.dataset
  let url = null
  try {
    url = await getModel(model, files, tools)
  } catch {
    // X3DOM tries the model's own address below
  }
  inline.setAttribute('url', url || model)
}

if (typeof document !== 'undefined') {
  document.querySelectorAll('inline[data-model]').forEach((inline) => loadModel(inline))
}
