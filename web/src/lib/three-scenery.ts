// The model's fixed parts: India from the app's own base map, roads, woods, towns, mountains.
import * as THREE from "three"

import type { XY } from "@/lib/motion"

export const LAND = 1.1 // land thickness
export const TOP = LAND + 0.02 // road level
export const BOARD = [-6, -34, 690, 700] as const // x0, y0, x1, y1 in map units

const COS = Math.cos((21 * Math.PI) / 180)
/** lon, lat -> map units: x east, y south. */
export const project = ([lon, lat]: number[]): XY => [(lon - 67.2) * COS * 24.4 + 6, (36.6 - lat) * 22.2]
export const X = (x: number) => (x - 330) / 10
export const Z = (y: number) => (y - 333) / 10

export interface Palette {
  sea: THREE.Color; land: THREE.Color; neighbour: THREE.Color; state: THREE.Color; edge: THREE.Color; lane: THREE.Color
  ink: THREE.Color; soft: THREE.Color; ride: THREE.Color; van: THREE.Color; bad: THREE.Color; serious: THREE.Color
  dark: boolean
}

interface BaseMap { features: { properties: { kind: string }; geometry: { type: string; coordinates: never } }[] }

/** Cut a ring to the board's edges (Sutherland–Hodgman). */
function clip(ring: number[][]): XY[] {
  let r = ring.map(project)
  for (const [axis, v, s] of [[0, BOARD[0], 1], [1, BOARD[1], 1], [0, BOARD[2], -1], [1, BOARD[3], -1]] as const) {
    const out: XY[] = []
    r.forEach((a, i) => {
      const b = r[(i + 1) % r.length]
      const ia = (a[axis] - v) * s >= 0, ib = (b[axis] - v) * s >= 0
      if (ia) out.push(a)
      if (ia !== ib) {
        const f = (v - a[axis]) / (b[axis] - a[axis])
        out.push([a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])])
      }
    })
    r = out
  }
  return r
}

const inside = (r: XY[], x: number, y: number) => {
  let c = false
  for (let i = 0, j = r.length - 1; i < r.length; j = i++)
    if (r[i][1] > y !== r[j][1] > y && x < ((r[j][0] - r[i][0]) * (y - r[i][1])) / (r[j][1] - r[i][1]) + r[i][0]) c = !c
  return c
}
const toRoad = (x: number, y: number, a: XY, b: XY) => {
  const dx = b[0] - a[0], dy = b[1] - a[1]
  const f = Math.min(Math.max(((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy), 0), 1)
  return Math.hypot(x - a[0] - f * dx, y - a[1] - f * dy)
}
/** Seeded, so the scenery is the same on every visit. */
const dice = (seed: number) => () => (seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296

export interface Scenery { sea: THREE.Mesh; table: THREE.MeshStandardMaterial; walls: THREE.MeshStandardMaterial }

export function buildScenery(scene: THREE.Scene, c: Palette, base: BaseMap, xy: Record<string, XY>, lanes: [string, string][], majors: Set<string>): Scenery {
  const std = (color: THREE.ColorRepresentation, p: THREE.MeshStandardMaterialParameters = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.85, ...p })
  const put = (geo: THREE.BufferGeometry, m: THREE.Material | THREE.Material[], cast = true) => {
    const mesh = new THREE.Mesh(geo, m)
    mesh.castShadow = cast
    mesh.receiveShadow = true
    scene.add(mesh)
    return mesh
  }
  // ---- sea, table and land
  const W = (BOARD[2] - BOARD[0]) / 10, H = (BOARD[3] - BOARD[1]) / 10
  const sea = put(new THREE.BoxGeometry(W, 2.4, H), std(c.sea, { roughness: 0.3 }))
  sea.position.set(X((BOARD[0] + BOARD[2]) / 2), -1.2, Z((BOARD[1] + BOARD[3]) / 2))
  const table = std(0xffffff, { roughness: 1 })
  put(new THREE.CircleGeometry(240, 48).rotateX(-Math.PI / 2), table, false).position.y = -2.4

  const rings = (kind: string) => base.features.filter((f) => f.properties.kind === kind).flatMap((f) => {
    const polys = (f.geometry.type === "Polygon" ? [f.geometry.coordinates] : f.geometry.coordinates) as unknown as number[][][][]
    return polys.map((p) => clip(p[0])).filter((r) => r.length > 3)
  })
  const slab = (list: XY[][], depth: number, top: THREE.Color, side: THREE.Color) =>
    put(new THREE.ExtrudeGeometry(list.map((r) => new THREE.Shape(r.map(([x, y]) => new THREE.Vector2(X(x), -Z(y))))), { depth, bevelEnabled: false }).rotateX(-Math.PI / 2), [std(top), std(side)])
  const india = rings("india")
  slab(rings("neighbour"), LAND * 0.55, c.neighbour, c.neighbour.clone().multiplyScalar(0.85))
  slab(india, LAND, c.land, c.edge)
  const seg: number[] = []
  for (const f of base.features) {
    if (f.properties.kind !== "state-line") continue
    const lines = (f.geometry.type === "LineString" ? [f.geometry.coordinates] : f.geometry.coordinates) as unknown as number[][][]
    for (const l of lines) for (let i = 0; i + 1 < l.length; i++) {
      const [a, b] = [project(l[i]), project(l[i + 1])]
      seg.push(X(a[0]), LAND + 0.012, Z(a[1]), X(b[0]), LAND + 0.012, Z(b[1]))
    }
  }
  scene.add(new THREE.LineSegments(new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(seg, 3)), new THREE.LineBasicMaterial({ color: c.state })))

  // ---- roads
  const o = new THREE.Object3D(), tint = new THREE.Color()
  const strip = (width: number, y: number, color: THREE.Color) => {
    const m = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 0.04, width), std(color), lanes.length)
    lanes.forEach(([a, b], i) => {
      const [p, q] = [xy[a], xy[b]], dx = X(q[0]) - X(p[0]), dz = Z(q[1]) - Z(p[1])
      o.position.set((X(p[0]) + X(q[0])) / 2, y, (Z(p[1]) + Z(q[1])) / 2)
      o.rotation.set(0, -Math.atan2(dz, dx), 0)
      o.scale.set(Math.hypot(dx, dz), 1, 1)
      o.updateMatrix()
      m.setMatrixAt(i, o.matrix)
    })
    m.receiveShadow = true
    scene.add(m)
  }
  strip(1.0, TOP, c.lane)
  strip(0.78, TOP + 0.02, c.dark ? c.edge : new THREE.Color(0xffffff))

  // ---- woods, mountains and towns: decoration only, kept clear of roads and hubs
  const rnd = dice(7), hubs = Object.values(xy)
  const free = (x: number, y: number, hub: number, road: number) =>
    india.some((r) => inside(r, x, y)) && hubs.every((h) => Math.hypot(h[0] - x, h[1] - y) > hub) && lanes.every(([a, b]) => toRoad(x, y, xy[a], xy[b]) > road)
  const many = (geo: THREE.BufferGeometry, m: THREE.Material | THREE.Material[], list: (() => void)[]) => {
    const mesh = new THREE.InstancedMesh(geo, m, Math.max(list.length, 1))
    mesh.count = list.length
    list.forEach((place, i) => { place(); o.updateMatrix(); mesh.setMatrixAt(i, o.matrix); mesh.setColorAt(i, tint) })
    mesh.castShadow = mesh.receiveShadow = true
    mesh.frustumCulled = false
    scene.add(mesh)
  }
  const place = (x: number, y: number, z: number, turn: number, sx: number, sy = sx) => { o.position.set(x, y, z); o.rotation.set(0, turn, 0); o.scale.set(sx, sy, sx) }

  const trees: number[][] = []
  for (let k = 0; k < 1100 && trees.length < 300; k++) {
    const cx = rnd() * 680, cy = rnd() * 690
    for (let i = 0; i < 5; i++) {
      const x = cx + (rnd() - 0.5) * 32, y = cy + (rnd() - 0.5) * 32
      if (free(x, y, 34, 11)) trees.push([X(x), Z(y), 0.5 + rnd() * 0.5, rnd()])
    }
  }
  const leaf = [new THREE.Color(c.dark ? 0x3c6e60 : 0x8fb39a), new THREE.Color(c.dark ? 0x2d5850 : 0x6f9c84)]
  many(new THREE.ConeGeometry(0.6, 1.5, 7), std(0xffffff, { flatShading: true }), trees.map(([x, z, s, r]) => () => { place(x, LAND + 1.02 * s, z, r * 6, s); tint.lerpColors(leaf[0], leaf[1], r) }))

  const range = [[74.2, 35.4], [76.4, 34], [78.6, 32.6], [79.6, 31.2], [82.5, 29.8], [86, 28.4], [89, 28.1], [92.5, 28.3], [95.5, 29]]
  const peaks: number[][] = []
  for (let i = 0; i < 90; i++) {
    const f = rnd() * (range.length - 1.001), k = Math.floor(f)
    const [x, y] = project([0, 1].map((d) => range[k][d] + (range[k + 1][d] - range[k][d]) * (f - k) + (d ? rnd() * 1.2 : 0)))
    if (x > BOARD[0] + 14 && x < BOARD[2] - 14 && y > BOARD[1] + 14 && hubs.every((h) => Math.hypot(h[0] - x, h[1] - y) > 32)) peaks.push([X(x), Z(y), 1.2 + rnd() * 1.2, 1.6 + rnd() * 2.6, rnd()])
  }
  const cone = new THREE.ConeGeometry(1, 1, 6, 5).toNonIndexed(), pos = cone.attributes.position, col = new Float32Array(pos.count * 3)
  const rock = new THREE.Color(c.dark ? 0x56636f : 0xb4bac3), snow = new THREE.Color(c.dark ? 0xc9d3de : 0xffffff)
  for (let i = 0; i < pos.count; i += 3) {
    const h = (pos.getY(i) + pos.getY(i + 1) + pos.getY(i + 2)) / 3
    for (let j = 0; j < 3; j++) (h > 0.05 ? snow : rock).toArray(col, (i + j) * 3)
  }
  cone.setAttribute("color", new THREE.BufferAttribute(col, 3))
  many(cone, std(0xffffff, { vertexColors: true, flatShading: true }), peaks.map(([x, z, w, h, r]) => () => { place(x, LAND * 0.55 + h / 2, z, r * 6, w, h); tint.set(0xffffff) }))

  // Windows are an emissive texture, so towns light up after dark at no extra cost.
  const g = document.createElement("canvas").getContext("2d")!
  g.canvas.width = 32
  g.canvas.height = 64
  g.fillRect(0, 0, 32, 64)
  for (let y = 4; y < 60; y += 8) for (let x = 4; x < 28; x += 8) if (rnd() > 0.3) { g.fillStyle = rnd() > 0.3 ? "#ffd58a" : "#fff1cf"; g.fillRect(x, y, 4, 5) }
  const win = new THREE.CanvasTexture(g.canvas)
  win.colorSpace = THREE.SRGBColorSpace
  win.magFilter = THREE.NearestFilter
  const walls = std(0xffffff, { emissive: 0xffffff, emissiveMap: win, emissiveIntensity: 0 }), roof = std(0xffffff), homes: number[][] = []
  for (const [id, [hx, hy]] of Object.entries(xy)) {
    const big = majors.has(id)
    for (let k = 0, n = 0; k < 150 && n < (big ? 13 : 5); k++) {
      const a = rnd() * 6.283, d = 15 + rnd() * (big ? 19 : 8), x = hx + Math.cos(a) * d, y = hy + Math.sin(a) * d
      if ((x > hx + 10 && Math.abs(y - hy - 4) < 14) || !free(x, y, 14, 9)) continue // keep the delivery yard clear
      homes.push([X(x), Z(y), 0.45 + rnd() * 0.35, big ? 0.7 + rnd() * rnd() * 3.4 : 0.45 + rnd() * 0.6, rnd()])
      n++
    }
  }
  const paint = (c.dark ? [0x5c6b7c, 0x6f7986, 0x525f70] : [0xf4f5f7, 0xe3e8ef, 0xd5dde8, 0xeee9e0]).map((v) => new THREE.Color(v))
  many(new THREE.BoxGeometry(1, 1, 1), [walls, walls, roof, roof, walls, walls], homes.map(([x, z, w, h, r]) => () => { place(x, LAND + h / 2, z, Math.floor(r * 4) * 0.4, w, h); tint.copy(paint[Math.floor(r * paint.length)]) }))
  return { sea, table, walls }
}

/** An open-bed truck, so the parcels it carries stay visible. */
export function truckModel(body: THREE.Color, dark: boolean) {
  const g = new THREE.Group(), m = (color: THREE.ColorRepresentation, roughness = 0.45) => new THREE.MeshStandardMaterial({ color, roughness })
  const add = (geo: THREE.BufferGeometry, mat: THREE.Material, x: number, y: number, z: number) => {
    const o = new THREE.Mesh(geo, mat)
    o.position.set(x, y, z)
    o.castShadow = true
    g.add(o)
  }
  const paint = m(body), cab = m(body.clone().multiplyScalar(dark ? 0.7 : 0.62)), tyre = m(0x1d2228, 0.9)
  add(new THREE.BoxGeometry(3.1, 0.22, 1.5), paint, -0.5, 0.52, 0)
  for (const z of [-0.7, 0.7]) add(new THREE.BoxGeometry(3.1, 0.34, 0.1), paint, -0.5, 0.78, z)
  add(new THREE.BoxGeometry(0.1, 0.34, 1.5), paint, -2, 0.78, 0)
  add(new THREE.BoxGeometry(0.95, 1.25, 1.45), cab, 1.62, 1.05, 0)
  add(new THREE.BoxGeometry(0.1, 0.5, 1.2), m(0xdbe8f5, 0.15), 2.08, 1.32, 0)
  const wheel = new THREE.CylinderGeometry(0.34, 0.34, 0.22, 14).rotateX(Math.PI / 2)
  for (const x of [-1.5, -0.7, 1.5]) for (const z of [-0.68, 0.68]) add(wheel, tyre, x, 0.34, z)
  for (const z of [-0.45, 0.45]) add(new THREE.BoxGeometry(0.08, 0.18, 0.26), new THREE.MeshBasicMaterial({ color: 0xfff1c2 }), 2.11, 0.72, z)
  const beam = new THREE.MeshBasicMaterial({ color: 0xffe9b0, transparent: true, opacity: 0, depthWrite: false, side: THREE.DoubleSide })
  const cone = new THREE.Mesh(new THREE.ConeGeometry(1.1, 4.4, 20, 1, true).rotateZ(Math.PI / 2).translate(4.3, 0.5, 0), beam)
  cone.scale.y = 0.35
  cone.position.y = 0.3
  g.add(cone)
  return { group: g, beam }
}
