import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ModelPreview from '../src/ModelPreview.vue'
import {
  isSupportedModelFormat, modelExtension, parseGlb, parseModelBuffer, parseObj, parseStl,
  projectTriangles,
} from '../src/modelPreview3d'

/** 构造一个最小 GLB：1 个网格、3 个顶点、1 个三角面、无节点变换。 */
function buildGlb() {
  const positions = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0])
  const indices = new Uint16Array([0, 1, 2])
  const positionBytes = new Uint8Array(positions.buffer)
  const indexBytes = new Uint8Array(indices.buffer)
  const bin = new Uint8Array(positionBytes.length + indexBytes.length + 2)
  bin.set(positionBytes, 0)
  const indexOffset = positionBytes.length
  bin.set(indexBytes, indexOffset)
  const json = {
    asset: { version: '2.0' },
    buffers: [{ byteLength: bin.length }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: positionBytes.length },
      { buffer: 0, byteOffset: indexOffset, byteLength: indexBytes.length },
    ],
    accessors: [
      { bufferView: 0, componentType: 5126, count: 3, type: 'VEC3' },
      { bufferView: 1, componentType: 5123, count: 3, type: 'SCALAR' },
    ],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 }, indices: 1 }] }],
  }
  const encoder = new TextEncoder()
  const jsonBytes = encoder.encode(JSON.stringify(json))
  const jsonPadded = (4 - (jsonBytes.length % 4)) % 4
  const binPadded = (4 - (bin.length % 4)) % 4
  const total = 12 + 8 + jsonBytes.length + jsonPadded + 8 + bin.length + binPadded
  const buffer = new ArrayBuffer(total)
  const view = new DataView(buffer)
  view.setUint32(0, 0x46546c67, true)
  view.setUint32(4, 2, true)
  view.setUint32(8, total, true)
  let offset = 12
  view.setUint32(offset, jsonBytes.length + jsonPadded, true)
  view.setUint32(offset + 4, 0x4e4f534a, true)
  new Uint8Array(buffer, offset + 8, jsonBytes.length).set(jsonBytes)
  offset += 8 + jsonBytes.length + jsonPadded
  view.setUint32(offset, bin.length + binPadded, true)
  view.setUint32(offset + 4, 0x004e4942, true)
  new Uint8Array(buffer, offset + 8, bin.length).set(bin)
  return buffer
}

function mountPreview(api: any) {
  return mount(ModelPreview, {
    props: { api, assetId: 'm1', name: '教室课桌' },
  })
}

describe('modelPreview3d 模型解析', () => {
  it('按扩展名识别格式并解析 OBJ 三角面', () => {
    expect(modelExtension(undefined, '.OBJ')).toBe('obj')
    expect(modelExtension('desk.glb?version=1')).toBe('glb')
    expect(isSupportedModelFormat('obj')).toBe(true)
    expect(isSupportedModelFormat('fbx')).toBe(false)
    const parsed = parseModelBuffer('v 0 0 0\nv 1 0 0\nv 0 1 0\nv 1 1 0\nf 1 2 3\nf 1 3 4', 'obj')
    expect(parsed.triangles.length).toBe(2)
    expect(parsed.format).toBe('obj')
    expect(parsed.radius).toBeGreaterThan(0)
  })

  it('解析 ASCII STL 与二进制 GLB', () => {
    const stl = parseStl(new TextEncoder().encode(
  'solid s\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid').buffer as ArrayBuffer)
    expect(stl.length).toBe(1)
    const glb = parseGlb(buildGlb())
    expect(glb.length).toBe(1)
    expect(glb[0][1][0]).toBeCloseTo(1)
  })

  it('把三角面投影为画布坐标并按深度排序', () => {
    const geometry = parseModelBuffer('v 0 0 0\nv 1 0 0\nv 0 1 0\nu 0 0 1\nf 1 2 3', 'obj')
    const projected = projectTriangles(geometry, { rotationX: 0.2, rotationY: 0.4, zoom: 1 }, 800, 480)
    expect(projected.length).toBe(1)
    expect(projected[0].points.length).toBe(3)
    expect(projected[0].points[0][0]).toBeGreaterThan(0)
    expect(projected[0].shade).toBeGreaterThanOrEqual(0)
    expect(projected[0].shade).toBeLessThanOrEqual(1)
  })

  it('不支持的格式不返回几何，由页面说明降级原因', () => {
    expect(parseObj('').length).toBe(0)
    expect(parseModelBuffer(new ArrayBuffer(8), 'fbx').triangles.length).toBe(0)
  })
})

describe('ModelPreview 弹窗', () => {
  it('无权限时说明原因并允许重试、关闭', async () => {
    const api = vi.fn(async () => { throw new Error('PERMISSION_DENIED') })
    const wrapper = mountPreview(api as any)
    await flushPromises()
    expect(wrapper.text()).toContain('教室课桌')
    expect(wrapper.text()).toContain('没有查看该模型文件的权限')
    expect(wrapper.findAll('button').some(item => item.text() === '重试')).toBe(true)
    await wrapper.findAll('button').find(item => item.text() === '重试')!.trigger('click')
    await flushPromises()
    expect(api).toHaveBeenCalledTimes(2)
    await wrapper.find('[aria-label="关闭模型预览"]').trigger('click')
    expect(wrapper.emitted('close')).toBeTruthy()
  })

  it('模型文件缺失时列出关联文件并给出缺文件原因', async () => {
    const api = vi.fn(async () => ({ data: {
      files: [{ file_id: 'f1', role: 'model', name: 'desk.glb', format: 'glb', bytes: 1024 }],
      renderable: false, readonly: true, supported_formats: ['glb'],
    } }))
    const wrapper = mountPreview(api as any)
    await flushPromises()
    expect(wrapper.text()).toContain('后台判定该素材当前不可渲染')
    expect(wrapper.text()).toContain('查看关联文件清单')
    expect(wrapper.text()).toContain('desk.glb')
  })

  it('后台缺失模型预览接口时如实说明，不显示假模型', async () => {
    const api = vi.fn(async () => ({ data: null }))
    const wrapper = mountPreview(api as any)
    await flushPromises()
    expect(wrapper.text()).toContain('后台没有返回模型预览信息')
    expect(wrapper.find('canvas').exists()).toBe(false)
  })
})
