/**
 * 三维模型轻量解析与软件渲染。
 *
 * 仓库当前没有 three 依赖，也不允许为本需求新增依赖包，因此这里只用浏览器原生能力：
 * 读取平台返回的模型文件，解析三角面（OBJ / STL / GLB），把顶点投影到二维画布并用画家算法着色。
 * 只读展示几何形状，不解析贴图、骨骼、动画和节点变换；无法解析的格式由调用方显示降级原因。
 */

export type Vec3 = [number, number, number]
export type Triangle = [Vec3, Vec3, Vec3]

export type ModelGeometry = {
  triangles: Triangle[]
  format: string
  /** 模型包围盒最长边，便于取景 */
  radius: number
  /** 原始三角面数，用于降级说明 */
  sourceTriangles: number
}

export type ModelView = { rotationX: number; rotationY: number; zoom: number }

export type ProjectedTriangle = {
  points: [number, number][]
  depth: number
  shade: number
}

const MODEL_FORMATS = ['obj', 'stl', 'glb'] as const
export type ModelFormat = typeof MODEL_FORMATS[number]

export function modelExtension(name?: string, format?: string) {
  const direct = String(format || '').toLowerCase().replace(/^\./, '')
  if (direct) return direct
  const match = String(name || '').toLowerCase().match(/\.([a-z0-9]+)(?:\?|#|$)/)
  return match ? match[1] : ''
}

export function isSupportedModelFormat(format: string) {
  return (MODEL_FORMATS as readonly string[]).includes(format)
}

/** 只读预览最多绘制这么多三角面，避免大模型卡住页面。 */
const MAX_RENDER_TRIANGLES = 60000

function pushTriangle(out: Triangle[], a: Vec3, b: Vec3, c: Vec3) {
  // 丢弃退化三角面（重复点或共线），避免投影后出现零面积面片
  if (a[0] === b[0] && a[1] === b[1] && a[2] === b[2]) return
  if (a[0] === c[0] && a[1] === c[1] && a[2] === c[2]) return
  if (b[0] === c[0] && b[1] === c[1] && b[2] === c[2]) return
  out.push([a, b, c])
}

/** 解析文本 OBJ，忽略法线、纹理坐标和材质，只保留面片几何。 */
export function parseObj(text: string): Triangle[] {
  const vertices: Vec3[] = []
  const triangles: Triangle[] = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const parts = line.split(/\s+/)
    if (parts[0] === 'v' && parts.length >= 4) {
      const x = Number(parts[1]), y = Number(parts[2]), z = Number(parts[3])
      if ([x, y, z].every(Number.isFinite)) vertices.push([x, y, z])
    } else if (parts[0] === 'f' && parts.length >= 4) {
      const indexes: number[] = []
      for (let i = 1; i < parts.length; i += 1) {
        const token = parts[i].split('/')[0]
        const index = Number(token)
        if (!Number.isFinite(index) || index === 0) continue
        indexes.push(index < 0 ? vertices.length + index : index - 1)
      }
      for (let i = 1; i + 1 < indexes.length; i += 1) {
        const a = vertices[indexes[0]], b = vertices[indexes[i]], c = vertices[indexes[i + 1]]
        if (a && b && c) pushTriangle(triangles, a, b, c)
      }
    }
  }
  return triangles
}

function readFloat32(view: DataView, offset: number) {
  return view.getFloat32(offset, true)
}

/** 解析二进制或 ASCII STL。 */
export function parseStl(buffer: ArrayBuffer): Triangle[] {
  const triangles: Triangle[] = []
  if (buffer.byteLength >= 84) {
    const view = new DataView(buffer)
    const count = view.getUint32(80, true)
    const expected = 84 + count * 50
    // 二进制 STL 的长度与声明面数一致；否则按 ASCII 处理
    if (count > 0 && expected <= buffer.byteLength) {
      let offset = 84
      for (let i = 0; i < count; i += 1) {
        offset += 12 // 跳过法线
        const a: Vec3 = [readFloat32(view, offset), readFloat32(view, offset + 4), readFloat32(view, offset + 8)]
        const b: Vec3 = [readFloat32(view, offset + 12), readFloat32(view, offset + 16), readFloat32(view, offset + 20)]
        const c: Vec3 = [readFloat32(view, offset + 24), readFloat32(view, offset + 28), readFloat32(view, offset + 32)]
        offset += 38
        if ([...a, ...b, ...c].every(Number.isFinite)) pushTriangle(triangles, a, b, c)
      }
      return triangles
    }
  }
  const text = new TextDecoder('utf-8', { fatal: false }).decode(buffer)
  const vertices: Vec3[] = []
  const pattern = /vertex\s+(-?[\d.eE+]+)\s+(-?[\d.eE+]+)\s+(-?[\d.eE+]+)/g
  let match: RegExpExecArray | null
  while ((match = pattern.exec(text)) !== null) {
    const value: Vec3 = [Number(match[1]), Number(match[2]), Number(match[3])]
    if (value.every(Number.isFinite)) vertices.push(value)
  }
  for (let i = 0; i + 2 < vertices.length; i += 3) {
    pushTriangle(triangles, vertices[i], vertices[i + 1], vertices[i + 2])
  }
  return triangles
}

const GLB_COMPONENTS: Record<number, number> = {
  5120: 1, // BYTE
  5121: 1, // UNSIGNED_BYTE
  5122: 2, // SHORT
  5123: 2, // UNSIGNED_SHORT
  5125: 4, // UNSIGNED_INT
  5126: 4, // FLOAT
}

function readComponent(view: DataView, offset: number, type: number, normalized: boolean): number {
  switch (type) {
    case 5120: return normalized ? view.getInt8(offset) / 127 : view.getInt8(offset)
    case 5121: return normalized ? view.getUint8(offset) / 255 : view.getUint8(offset)
    case 5122: return normalized ? view.getInt16(offset, true) / 32767 : view.getInt16(offset, true)
    case 5123: return normalized ? view.getUint16(offset, true) / 65535 : view.getUint16(offset, true)
    case 5125: return view.getUint32(offset, true)
    case 5126: return view.getFloat32(offset, true)
    default: return Number.NaN
  }
}

type GlbAccessor = {
  bufferView?: number
  byteOffset?: number
  componentType: number
  count: number
  type: string
  normalized?: boolean
}

type GlbBufferView = { buffer: number; byteOffset?: number; byteLength: number; byteStride?: number }

function readAccessor(view: DataView, accessor: GlbAccessor, bufferViews: GlbBufferView[], binOffset: number): number[][] {
  const components: Record<string, number> = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT4: 16 }
  const size = components[accessor.type] || 1
  const componentSize = GLB_COMPONENTS[accessor.componentType] || 0
  const bufferView = accessor.bufferView !== undefined ? bufferViews[accessor.bufferView] : undefined
  if (!bufferView || !componentSize) return []
  const stride = bufferView.byteStride || size * componentSize
  const base = binOffset + (bufferView.byteOffset || 0) + (accessor.byteOffset || 0)
  const out: number[][] = []
  for (let i = 0; i < accessor.count; i += 1) {
    const row: number[] = []
    for (let j = 0; j < size; j += 1) {
      const offset = base + i * stride + j * componentSize
      if (offset + componentSize > view.byteLength) return out
      row.push(readComponent(view, offset, accessor.componentType, Boolean(accessor.normalized)))
    }
    out.push(row)
  }
  return out
}

/**
 * 解析 GLB（glTF 的二进制容器）中的三角面几何。
 * 只读取内嵌 buffer 中 POSITION 与索引，不应用节点变换、材质与贴图。
 */
export function parseGlb(buffer: ArrayBuffer): Triangle[] {
  const triangles: Triangle[] = []
  const view = new DataView(buffer)
  if (buffer.byteLength < 20 || view.getUint32(0, true) !== 0x46546c67) return triangles
  let offset = 12
  let json: any = null
  let binOffset = -1
  let binLength = 0
  while (offset + 8 <= buffer.byteLength) {
    const length = view.getUint32(offset, true)
    const type = view.getUint32(offset + 4, true)
    const start = offset + 8
    if (start + length > buffer.byteLength) break
    if (type === 0x4e4f534a) {
      const text = new TextDecoder('utf-8').decode(new Uint8Array(buffer, start, length))
      try { json = JSON.parse(text.replace(/\u0000+$/g, '').trim()) } catch { json = null }
    } else if (type === 0x004e4942) {
      binOffset = start
      binLength = length
    }
    offset = start + length + ((4 - (length % 4)) % 4)
  }
  if (!json || binOffset < 0) return triangles
  const accessors: GlbAccessor[] = json.accessors || []
  const bufferViews: GlbBufferView[] = json.bufferViews || []
  const meshes: any[] = json.meshes || []
  for (const mesh of meshes) {
    for (const primitive of mesh.primitives || []) {
      const positionAccessor = accessors[primitive.attributes?.POSITION]
      if (!positionAccessor) continue
      const positions = readAccessor(view, positionAccessor, bufferViews, binOffset)
      const vertices: Vec3[] = positions
        .filter(row => row.length >= 3 && row.every(Number.isFinite))
        .map(row => [row[0], row[1], row[2]] as Vec3)
      if (!vertices.length) continue
      if (primitive.indices !== undefined) {
        const indexAccessor = accessors[primitive.indices]
        if (!indexAccessor) continue
        const indexes = readAccessor(view, indexAccessor, bufferViews, binOffset).map(row => row[0])
        for (let i = 0; i + 2 < indexes.length; i += 3) {
          const a = vertices[indexes[i]], b = vertices[indexes[i + 1]], c = vertices[indexes[i + 2]]
          if (a && b && c) pushTriangle(triangles, a, b, c)
        }
      } else {
        for (let i = 0; i + 2 < vertices.length; i += 3) {
          pushTriangle(triangles, vertices[i], vertices[i + 1], vertices[i + 2])
        }
      }
    }
  }
  return triangles
}

/** 统一入口：按扩展名选择解析器。 */
export function parseModelBuffer(data: ArrayBuffer | string, format: string): ModelGeometry {
  const kind = format.toLowerCase().replace(/^\./, '')
  let triangles: Triangle[] = []
  if (kind === 'obj') {
    triangles = parseObj(typeof data === 'string' ? data : new TextDecoder().decode(data))
  } else if (kind === 'stl') {
    const buffer = typeof data === 'string'
      ? new TextEncoder().encode(data).buffer as ArrayBuffer : data
    triangles = parseStl(buffer)
  } else if (kind === 'glb') {
    if (typeof data === 'string') return { triangles, format: kind, radius: 1, sourceTriangles: 0 }
    triangles = parseGlb(data)
  }
  return finalizeGeometry(triangles, kind)
}

function finalizeGeometry(triangles: Triangle[], format: string): ModelGeometry {
  const source = triangles.length
  let limited = triangles
  if (triangles.length > MAX_RENDER_TRIANGLES) {
    // 均匀抽样，只影响预览清晰度，不改动文件本身
    const step = Math.ceil(triangles.length / MAX_RENDER_TRIANGLES)
    limited = triangles.filter((_, index) => index % step === 0)
  }
  let min: Vec3 = [Infinity, Infinity, Infinity]
  let max: Vec3 = [-Infinity, -Infinity, -Infinity]
  for (const triangle of limited) {
    for (const vertex of triangle) {
      for (let axis = 0; axis < 3; axis += 1) {
        min[axis] = Math.min(min[axis], vertex[axis])
        max[axis] = Math.max(max[axis], vertex[axis])
      }
    }
  }
  if (!Number.isFinite(min[0])) { min = [0, 0, 0]; max = [0, 0, 0] }
  const center: Vec3 = [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2]
  const extent = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2], 0.0001)
  const scale = 1 / extent
  const normalized: Triangle[] = limited.map(triangle => triangle.map(vertex => [
    (vertex[0] - center[0]) * scale,
    (vertex[1] - center[1]) * scale,
    (vertex[2] - center[2]) * scale,
  ] as Vec3) as Triangle)
  return { triangles: normalized, format, radius: extent / 2, sourceTriangles: source }
}

/** 把归一化后的三角面投影到画布坐标，按深度从远到近返回，附带简单方向光照。 */
export function projectTriangles(
  geometry: ModelGeometry, view: ModelView, width: number, height: number,
): ProjectedTriangle[] {
  const cosX = Math.cos(view.rotationX), sinX = Math.sin(view.rotationX)
  const cosY = Math.cos(view.rotationY), sinY = Math.sin(view.rotationY)
  const zoom = Math.max(0.2, Math.min(8, view.zoom || 1))
  const scale = Math.min(width, height) * 0.42 * zoom
  const cx = width / 2, cy = height / 2
  const light: Vec3 = [-0.4, -0.7, 0.6]
  const lightLength = Math.hypot(light[0], light[1], light[2]) || 1
  const result: ProjectedTriangle[] = []
  for (const triangle of geometry.triangles) {
    const rotated = triangle.map(vertex => {
      const x = vertex[0] * cosY - vertex[2] * sinY
      const z = vertex[0] * sinY + vertex[2] * cosY
      const y = vertex[1] * cosX - z * sinX
      const zz = vertex[1] * sinX + z * cosX
      return [x, y, zz] as Vec3
    }) as Triangle
    const [a, b, c] = rotated
    const edge1: Vec3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]]
    const edge2: Vec3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]]
    const normal: Vec3 = [
      edge1[1] * edge2[2] - edge1[2] * edge2[1],
      edge1[2] * edge2[0] - edge1[0] * edge2[2],
      edge1[0] * edge2[1] - edge1[1] * edge2[0],
    ]
    const normalLength = Math.hypot(normal[0], normal[1], normal[2])
    if (normalLength < 1e-9) continue
    const shade = Math.abs(
      (normal[0] * light[0] + normal[1] * light[1] + normal[2] * light[2]) / (normalLength * lightLength),
    )
    const points = rotated.map(vertex => [
      cx + vertex[0] * scale,
      cy - vertex[1] * scale,
    ] as [number, number]) as [number, number][]
    const depth = (a[2] + b[2] + c[2]) / 3
    result.push({ points, depth, shade })
  }
  result.sort((left, right) => left.depth - right.depth)
  return result
}

export type Canvas2DContextLike = {
  clearRect: (x: number, y: number, w: number, h: number) => void
  beginPath: () => void
  moveTo: (x: number, y: number) => void
  lineTo: (x: number, y: number) => void
  closePath: () => void
  fill: () => void
  fillStyle: string
  strokeStyle: string
  lineWidth: number
  stroke: () => void
}

/** 在 2D 画布上绘制投影结果；每个三角面按方向光着色，并描边便于辨认边缘。 */
export function drawModel(
  context: Canvas2DContextLike, triangles: ProjectedTriangle[],
  width: number, height: number,
) {
  context.clearRect(0, 0, width, height)
  for (const triangle of triangles) {
    const value = Math.round(90 + triangle.shade * 145)
    context.fillStyle = `rgb(${Math.min(235, value)}, ${Math.min(240, value + 6)}, ${Math.min(245, value + 12)})`
    context.strokeStyle = 'rgba(64, 92, 110, 0.35)'
    context.lineWidth = 0.6
    context.beginPath()
    triangle.points.forEach((point, index) => {
      if (index === 0) context.moveTo(point[0], point[1])
      else context.lineTo(point[0], point[1])
    })
    context.closePath()
    context.fill()
    context.stroke()
  }
}
