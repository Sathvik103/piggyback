import { useTheme } from "next-themes"
import { useEffect, useRef } from "react"
import * as THREE from "three"
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js"
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js"

import type { Motion, NetworkGeo } from "@/lib/api"
import { type Journey, locate, onRoad, type Place, type XY } from "@/lib/motion"
import { buildScenery, type Palette, project, TOP, truckModel, X, Z } from "@/lib/three-scenery"

// The network as a tabletop model. Every box is one parcel of the plan: stacked where it
// waits, on the bed of the truck it rides, then in a white pile where it is delivered.
// Small dark blocks are the other scheduled trucks. Nothing here is scripted: positions
// come from the plan's legs at the times the planner expects.

export type Shot = { cam: "home" } | { cam: "hub"; hub: string } | { cam: "road"; hub: string; to: string } | { cam: "follow" }

export interface NetworkSceneProps {
  geo: NetworkGeo
  motion: Motion
  journeys: Journey[]
  /** Hours after the scenario's start. */
  t: number
  /** IST hour of day at t = 0, so the sun matches the clock. */
  startHour: number
  playing: boolean
  followed?: Journey | null
  shot: Shot
  closedHubs?: Set<string>
  onHubClick?: (hub: string) => void
  onUnavailable: () => void
}

const BASEMAP_URL = `${import.meta.env.BASE_URL}basemap/india.json`
const CAR = 0.56 // vehicle size

/** Theme colours are oklch() or hex: let the browser convert them by painting one pixel. */
function palette(dark: boolean): Palette {
  const g = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!
  const css = getComputedStyle(document.documentElement)
  const get = (v: string) => {
    g.fillStyle = css.getPropertyValue(v).trim() || "#888"
    g.fillRect(0, 0, 1, 1)
    const [r, gr, b] = g.getImageData(0, 0, 1, 1).data
    return new THREE.Color().setRGB(r / 255, gr / 255, b / 255, THREE.SRGBColorSpace)
  }
  // The flat map's dark land is nearly black; a lit model needs a little more to work with.
  const lift = (v: string, k: number) => (dark ? get(v).multiplyScalar(k) : get(v))
  return {
    sea: dark ? new THREE.Color(0x24384c) : new THREE.Color(0xb9d2ea), land: dark ? lift("--map-land", 3.2) : new THREE.Color(0xf7f4ec),
    neighbour: dark ? lift("--map-neighbour", 2.6) : get("--map-neighbour"), state: dark ? new THREE.Color(0x55616f) : new THREE.Color(0xd6d0c2),
    edge: dark ? new THREE.Color(0x46525f) : new THREE.Color(0xcfc8b8), lane: lift("--map-lane", 1.5), ink: get("--foreground"), soft: get("--muted-foreground"),
    ride: get("--s1"), van: get("--s2"), bad: get("--critical"), serious: get("--serious"), dark,
  }
}

function label(text: string, c: Palette, strong: boolean) {
  const g = document.createElement("canvas").getContext("2d")!
  const font = `${strong ? 800 : 650} 42px "Geist Variable", sans-serif`
  g.font = font
  const w = Math.ceil(g.measureText(text).width) + 24
  g.canvas.width = w
  g.canvas.height = 64
  g.font = font
  g.lineJoin = "round"
  g.lineWidth = 11
  g.textBaseline = "middle"
  g.strokeStyle = c.dark ? "#10151b" : "#ffffff"
  g.fillStyle = c.dark ? "#f4f6f8" : "#1a2029"
  g.strokeText(text, 12, 34)
  g.fillText(text, 12, 34)
  const map = new THREE.CanvasTexture(g.canvas)
  map.colorSpace = THREE.SRGBColorSpace
  return { map, ratio: w / 64 }
}

export function NetworkScene(props: NetworkSceneProps) {
  const { geo, onUnavailable } = props
  const box = useRef<HTMLDivElement>(null)
  const live = useRef({ ...props, wake: () => {} })
  Object.assign(live.current, props)
  const { resolvedTheme } = useTheme()

  useEffect(() => {
    const el = box.current
    if (!el || !resolvedTheme) return
    let stop = () => {}
    let gone = false
    fetch(BASEMAP_URL)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error("base map"))))
      .then((base) => { if (!gone) stop = run(el, base, resolvedTheme === "dark", live.current, geo) })
      .catch(() => { if (!gone) onUnavailable() })
    return () => { gone = true; stop() }
  }, [geo, resolvedTheme, onUnavailable])

  useEffect(() => live.current.wake()) // any new prop is a reason to redraw

  return (
    <div ref={box} className="relative h-full w-full overflow-hidden" role="img"
      aria-label="3D model of the network. Boxes are parcels: stacked where they wait, carried by trucks, then piled where they are delivered. The Map view shows the same network with a button for each hub." />
  )
}

function run(el: HTMLDivElement, base: Parameters<typeof buildScenery>[2], dark: boolean, s: NetworkSceneProps & { wake: () => void }, geo: NetworkGeo) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" }) // throws without WebGL
  const c = palette(dark), touch = matchMedia("(pointer: coarse)").matches, calm = matchMedia("(prefers-reduced-motion: reduce)").matches
  renderer.setPixelRatio(Math.min(devicePixelRatio, touch ? 1.75 : 2))
  renderer.shadowMap.enabled = true
  renderer.toneMapping = THREE.NeutralToneMapping
  renderer.domElement.setAttribute("aria-hidden", "true")
  el.appendChild(renderer.domElement)

  const names: Record<string, string> = {}, xy: Record<string, XY> = {}, sorts: [string, number][] = []
  const lanes: [string, string][] = [], seen = new Set<string>()
  for (const f of geo.features) {
    if (f.properties.kind === "hub") {
      names[f.id] = String(f.properties.name)
      xy[f.id] = project(f.geometry.coordinates as number[])
      sorts.push([f.id, Number(f.properties.sort_capacity_per_h)])
    } else {
      const pair = [String(f.properties.from_hub), String(f.properties.to_hub)].sort() as [string, string]
      if (!seen.has(pair.join())) { seen.add(pair.join()); lanes.push(pair) }
    }
  }
  const ids = Object.keys(xy), majors = new Set(sorts.sort((a, b) => b[1] - a[1]).slice(0, 8).map(([h]) => h))
  const at = Object.fromEntries(ids.map((h) => [h, new THREE.Vector3(X(xy[h][0]), TOP, Z(xy[h][1]))]))

  const scene = new THREE.Scene(), sky = new THREE.Color()
  scene.background = sky
  const pm = new THREE.PMREMGenerator(renderer), env = pm.fromScene(new RoomEnvironment(), 0.04)
  scene.environment = env.texture
  const sun = new THREE.DirectionalLight()
  sun.castShadow = true
  sun.shadow.mapSize.setScalar(touch ? 2048 : 4096)
  Object.assign(sun.shadow.camera, { left: -50, right: 50, top: 50, bottom: -50, near: 5, far: 150 })
  sun.shadow.bias = -0.0004
  sun.shadow.normalBias = 0.05
  scene.add(sun)
  const { table, walls } = buildScenery(scene, c, base, xy, lanes, majors)

  // ---------------------------------------------------------------- hubs, parcels, trucks
  const pads = Object.fromEntries(ids.map((h) => {
    const m = new THREE.Mesh(new THREE.CylinderGeometry(0.95, 1.08, 0.22, 32), new THREE.MeshStandardMaterial({ color: c.ink, roughness: 0.7 }))
    m.position.copy(at[h]).y += 0.11
    m.castShadow = m.receiveShadow = true
    scene.add(m)
    return [h, m]
  }))
  const tags = Object.fromEntries(ids.map((h) => {
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ depthTest: false, sizeAttenuation: false, toneMapped: false }))
    sp.renderOrder = 10
    scene.add(sp)
    return [h, { sp, ratio: 1, strong: null as boolean | null }]
  }))
  const setTag = (h: string, strong: boolean, force = false) => {
    const tag = tags[h]
    if (tag.strong === strong && !force) return
    const l = label(names[h], c, strong)
    tag.sp.material.map?.dispose()
    tag.sp.material.map = l.map
    tag.sp.material.needsUpdate = true
    Object.assign(tag, { ratio: l.ratio, strong })
  }
  const cap = Math.max(s.journeys.length * 3 + 100, 600)
  const crates = new THREE.InstancedMesh(new THREE.BoxGeometry(0.46, 0.4, 0.46), new THREE.MeshStandardMaterial({ roughness: 0.75 }), cap)
  crates.castShadow = crates.receiveShadow = true
  crates.frustumCulled = false
  scene.add(crates)
  const card = [new THREE.Color(0xc58a4c), new THREE.Color(0xc58a4c), new THREE.Color(0xb27a3f)], white = new THREE.Color(0xffffff)
  const o = new THREE.Object3D()
  let used = 0
  const crate = (x: number, y: number, z: number, turn: number, color: THREE.Color, size: number) => {
    if (used >= cap) return
    o.position.set(x, y, z)
    o.rotation.set(0, turn, 0)
    o.scale.setScalar(Math.max(size, 0.001))
    o.updateMatrix()
    crates.setMatrixAt(used, o.matrix)
    crates.setColorAt(used++, color)
  }
  /** A tidy stack; the newest box drops in or lifts out as `n` eases. Returns its height. */
  const pile = (x: number, z: number, n: number, tint?: THREE.Color) => {
    const side = n > 48 ? 5 : n > 27 ? 4 : n > 8 ? 3 : 2, gap = 0.5
    for (let i = 0; i < Math.ceil(n - 0.01); i++) {
      const layer = Math.floor(i / side ** 2), q = i % side ** 2, f = Math.min(n - i, 1), jitter = ((i * 37) % 11) / 11 - 0.5
      crate(x + ((q % side) - (side - 1) / 2) * gap, TOP + 0.42 + layer * 0.41 + (1 - f) * 2, z + (Math.floor(q / side) - (side - 1) / 2) * gap, jitter * 0.2, tint ?? card[i % 3], Math.min(f * 2, 1))
    }
    return Math.ceil(n / side ** 2) * 0.41
  }
  const fleet: Record<"ride" | "van", ReturnType<typeof truckModel>[]> = { ride: [], van: [] }
  const truck = (kind: "ride" | "van", i: number) => {
    let v = fleet[kind][i]
    if (!v) {
      v = fleet[kind][i] = truckModel(c[kind], dark)
      v.group.scale.setScalar(CAR)
      scene.add(v.group)
    }
    return v
  }
  const others = new THREE.InstancedMesh(new THREE.BoxGeometry(0.8, 0.3, 0.32), new THREE.MeshStandardMaterial({ color: c.soft, roughness: 0.6 }), Math.max(s.motion.legs.length, 1))
  others.castShadow = true
  others.frustumCulled = false
  scene.add(others)
  /** Keep left, as on Indian roads. */
  const lane = (p: { x: number; y: number; turn: number }) => [X(p.x) + Math.sin(p.turn) * 0.26, Z(p.y) - Math.cos(p.turn) * 0.26]

  // ---------------------------------------------------------------- the followed parcel's route
  const arcs = new THREE.Group()
  scene.add(arcs)
  let drawn: Journey | null | undefined
  function route(j: Journey | null | undefined) {
    if (drawn === j) return
    drawn = j
    arcs.traverse((m) => { if (m instanceof THREE.Mesh) { m.geometry.dispose(); (m.material as THREE.Material).dispose() } })
    arcs.clear()
    let i = 0
    const rides = j?.rides ?? []
    while (i < rides.length) {
      let e = i // consecutive legs on one trip are one arc
      while (e + 1 < rides.length && rides[e + 1].key === rides[i].key) e++
      const pts = [rides[i].from, ...rides.slice(i, e + 1).map((r) => r.to)].map((h) => at[h])
      const chord = new THREE.CatmullRomCurve3(pts, false, "centripetal"), rise = Math.min(2 + pts[0].distanceTo(pts[pts.length - 1]) * 0.15, 8), n = 60
      const arc = new THREE.CatmullRomCurve3(Array.from({ length: n + 1 }, (_, k) => { const v = chord.getPointAt(k / n); v.y += 0.4 + Math.sin((k / n) * Math.PI) * rise; return v }))
      const col = rides[i].dedicated ? c.van : c.ride
      arcs.add(new THREE.Mesh(new THREE.TubeGeometry(arc, 120, 0.12, 8), new THREE.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: dark ? 0.8 : 0.3, roughness: 0.4 })))
      i = e + 1
    }
    for (const h of ids) setTag(h, Boolean(j && (j.at === h || j.to === h)))
  }
  document.fonts?.ready.then(() => { for (const h of ids) setTag(h, Boolean(tags[h].strong), true); wake() })

  // ---------------------------------------------------------------- time of day
  const day = dark ? new THREE.Color(0x1a2530) : new THREE.Color(0xe6eef7), night = new THREE.Color(dark ? 0x0a0f15 : 0x26374a), dusk = new THREE.Color(0xf0b48a)
  const warm = new THREE.Color(0xfff4e2), low = new THREE.Color(0xffb984), moon = new THREE.Color(0x9fc0f0)
  function light(t: number) {
    const h = (((s.startHour + t) % 24) + 24) % 24, up = Math.cos(((h - 12.5) / 24) * 2 * Math.PI)
    const d = THREE.MathUtils.smoothstep(up, -0.35, 0.3), gold = Math.max(0, 1 - Math.abs(up - 0.02) / 0.3), a = ((h - 6.5) / 12) * Math.PI, full = dark ? 0.6 : 1
    sun.color.lerpColors(moon, warm, d).lerp(low, gold * 0.7)
    sun.intensity = 1 + d * 1.5 * full
    sun.position.set(-Math.cos(a) * 44 * (up > -0.1 ? 1 : 0.6), 36 + Math.max(up, 0) * 24, -22)
    scene.environmentIntensity = 0.26 + d * 0.3 * full
    sky.lerpColors(night, day, d).lerp(dusk, gold * (dark ? 0.1 : 0.22))
    table.color.copy(sky)
    walls.emissiveIntensity = (1 - d) * 1.4
    return (1 - d) * 0.13
  }

  // ---------------------------------------------------------------- camera
  const camera = new THREE.PerspectiveCamera(32, 1, 0.5, 400), controls = new OrbitControls(camera, renderer.domElement)
  Object.assign(controls, { enableDamping: true, maxPolarAngle: 1.36, minDistance: 10, maxDistance: 220, enablePan: !touch, zoomToCursor: true })
  renderer.domElement.style.touchAction = touch ? "pan-y" : "none" // a vertical swipe still scrolls the page
  const home = new THREE.Vector3(), aim = new THREE.Vector3(), want = new THREE.Vector3(), look = new THREE.Vector3()
  let tagScale = 1, awake = 0, visible = true, first = true, held = false, idle = 0, returning = false
  function wake(ms = 900) { awake = Math.max(awake, performance.now() + ms) }
  s.wake = wake
  controls.addEventListener("change", () => wake())
  controls.addEventListener("start", () => { held = true })
  controls.addEventListener("end", () => { held = false; idle = performance.now() + 4000 })
  const size = new ResizeObserver(([e]) => {
    const { width, height } = e.contentRect
    if (!width || !height) return
    renderer.setSize(width, height)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    const d = Math.max(100, 56 / (0.573 * camera.aspect))
    aim.set(-2, 0, 9) // leaves room for the controls along the bottom
    home.set(aim.x - d * 0.12, d * 0.77, aim.z + d * 0.62)
    tagScale = Math.min(Math.max(520 / height, 0.62), 1.3)
    if (first) { camera.position.copy(home); controls.target.copy(aim); first = false }
    wake()
  })
  size.observe(el)
  const eye = new IntersectionObserver(([e]) => { visible = e.isIntersecting; wake() })
  eye.observe(el)

  // A click picks the nearest hub; a drag does not.
  let down: [number, number] | null = null
  const press = (e: PointerEvent) => { down = [e.clientX, e.clientY] }
  const release = (e: PointerEvent) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return
    const r = el.getBoundingClientRect()
    let best = 34, hit: string | null = null
    for (const h of ids) {
      const v = at[h].clone().project(camera), d = Math.hypot((v.x * 0.5 + 0.5) * r.width + r.left - e.clientX, (0.5 - v.y * 0.5) * r.height + r.top - e.clientY)
      if (v.z < 1 && d < best) { best = d; hit = h }
    }
    if (hit) s.onHubClick?.(hit)
  }
  renderer.domElement.addEventListener("pointerdown", press)
  renderer.domElement.addEventListener("pointerup", release)

  // ---------------------------------------------------------------- frame
  const shown: Record<string, { wait: number | null; done: number | null }> = Object.fromEntries(ids.map((h) => [h, { wait: null, done: null }]))
  let raf = 0, then = performance.now(), t = s.t
  function frame(now: number) {
    raf = requestAnimationFrame(frame)
    const dt = Math.min((now - then) / 1000, 0.1)
    then = now
    if (!visible || (!s.playing && now > awake)) return
    t = Math.abs(s.t - t) > 6 ? s.t : t + (s.t - t) * Math.min(dt * 14, 1) // the page ticks a few times a second; glide between
    route(s.followed)
    const glow = light(t), chase = s.shot.cam === "follow"
    arcs.visible = !chase // it would hang in front of the chase camera

    const wait: Record<string, number> = {}, done: Record<string, number> = {}, moving: Record<string, Place & { n: number; mine: boolean }> = {}
    let mine: Place | null = null
    for (const j of s.journeys) {
      const p = locate(j, t, xy)
      if (p.hub) (p.done ? done : wait)[p.hub] = ((p.done ? done : wait)[p.hub] ?? 0) + 1
      else {
        const m = (moving[p.key!] ??= { ...p, n: 0, mine: false })
        m.n++
        if (j.id === s.followed?.id) m.mine = true
      }
      if (j.id === s.followed?.id) mine = p
    }

    used = 0
    let busy = false
    const ease = (d: number | null, n: number) => {
      const v = d === null ? n : d + (n - d) * Math.min(dt * 7, 1)
      if (Math.abs(n - v) < 0.02) return n
      busy = true
      return v
    }
    for (const h of ids) {
      const d = shown[h], p = at[h]
      d.wait = ease(d.wait, wait[h] ?? 0)
      d.done = ease(d.done, done[h] ?? 0)
      const tall = pile(p.x, p.z, d.wait)
      if (d.done > 0) pile(p.x + 2, p.z + 0.3, d.done, white)
      pads[h].material.color.copy(s.closedHubs?.has(h) ? c.bad : c.ink)
      const tag = tags[h], px = (tag.strong ? 0.036 : 0.029) * tagScale
      tag.sp.scale.set(px * tag.ratio, px, 1)
      tag.sp.position.set(p.x, p.y + Math.max(tall, 0.25) + 1.05, p.z)
    }
    // Where names would collide, the more important one stays.
    camera.updateMatrixWorld()
    const taken: number[][] = [], rank = (h: string) => (tags[h].strong ? 1000 : 0) + (s.closedHubs?.has(h) ? 500 : 0) + (wait[h] ?? 0) * 4 + (majors.has(h) ? 6 : 0)
    for (const h of [...ids].sort((a, b) => rank(b) - rank(a))) {
      const { sp } = tags[h], v = sp.position.clone().project(camera), hh = sp.scale.y * 1.75, hw = (sp.scale.x * 1.75) / camera.aspect
      sp.visible = v.z < 1 && !taken.some((q) => Math.abs(q[0] - v.x) < q[2] + hw && Math.abs(q[1] - v.y) < q[3] + hh)
      if (sp.visible) taken.push([v.x, v.y, hw, hh * 0.8])
    }

    const n = { ride: 0, van: 0 }
    for (const m of Object.values(moving)) {
      const kind = m.dedicated ? "van" : "ride", v = truck(kind, n[kind]++), turn = m.turn!, [x, z] = lane(m as { x: number; y: number; turn: number })
      const bob = calm ? 0 : Math.sin(now / 55 + n[kind] * 2) * 0.012, cos = Math.cos(turn), sin = Math.sin(turn)
      v.beam.opacity = glow
      v.group.visible = true
      v.group.position.set(x, TOP + 0.03 + bob, z)
      v.group.rotation.y = -turn
      for (let i = 0; i < Math.min(m.n, 12); i++) {
        const a = (((i % 6) % 3) * 0.78 - 1.5) * CAR, b = (Math.floor((i % 6) / 3) - (m.n > 3 ? 0.5 : 0)) * 0.7 * CAR
        crate(x + cos * a - sin * b, TOP + 0.03 + (0.84 + Math.floor(i / 6) * 0.66) * CAR + bob, z + sin * a + cos * b, -turn, m.mine && i === 0 ? white : card[i % 3], 0.8)
      }
    }
    for (const k of ["ride", "van"] as const) for (let i = n[k]; i < fleet[k].length; i++) fleet[k][i].group.visible = false
    crates.count = used
    crates.instanceMatrix.needsUpdate = true
    if (crates.instanceColor) crates.instanceColor.needsUpdate = true
    let g = 0
    for (const l of s.motion.legs) {
      const p = onRoad(l, t, xy)
      if (!p || moving[l[1]]) continue
      const [x, z] = lane(p)
      o.position.set(x, TOP + 0.19, z)
      o.rotation.set(0, -p.turn, 0)
      o.scale.setScalar(1)
      o.updateMatrix()
      others.setMatrixAt(g++, o.matrix)
    }
    others.count = g
    others.instanceMatrix.needsUpdate = true

    // Camera: a planned shot, or chase the parcel, or ease home once, then leave it to the user.
    const { shot } = s
    let pull = 0
    if (shot.cam === "hub" || shot.cam === "road") {
      const a = (calm ? 0 : now / 9000) + 0.6, p = at[shot.hub]
      if (shot.cam === "hub") { look.set(p.x, TOP + 1, p.z); want.set(p.x + Math.cos(a) * 11, 8, p.z + Math.abs(Math.sin(a)) * 7 + 8) }
      else { look.lerpVectors(p, at[shot.to], 0.5); want.set(look.x - 5 + Math.sin(a) * 4, 11, look.z + 18) }
      pull = 1.7
    } else if (shot.cam === "follow" && mine) {
      if (mine.hub) {
        const p = at[mine.hub], a = calm ? 0.8 : now / 5200
        look.set(p.x, TOP + 0.6, p.z)
        want.set(p.x + Math.cos(a) * 11, 8, p.z + Math.sin(a) * 11)
      } else {
        const [x, z] = lane(mine as { x: number; y: number; turn: number })
        look.set(x, TOP + 0.6, z)
        want.set(x - Math.cos(mine.turn!) * 12, 7.4, z - Math.sin(mine.turn!) * 12 + 4)
      }
      pull = 2.2
    } else if (returning) {
      want.copy(home)
      look.copy(aim)
      pull = 2.6
      if (held || camera.position.distanceTo(home) < 0.4) returning = false
    }
    if (shot.cam !== "home") returning = true
    if (pull) {
      if (!held) camera.position.lerp(want, 1 - Math.exp(-dt * pull))
      controls.target.lerp(look, 1 - Math.exp(-dt * pull * (shot.cam === "follow" ? 2.3 : 1)))
      wake(200)
    }
    controls.autoRotate = !calm && s.playing && shot.cam === "home" && !returning && !held && now > idle
    controls.autoRotateSpeed = 0.3
    controls.update(dt)
    if (busy) wake(200)
    renderer.render(scene, camera)
    if (!el.dataset.sceneReady) el.dataset.sceneReady = "true" // end-to-end tests wait for it
  }
  raf = requestAnimationFrame(frame)

  return () => {
    cancelAnimationFrame(raf)
    size.disconnect()
    eye.disconnect()
    controls.dispose()
    scene.traverse((m) => {
      if (!(m instanceof THREE.Mesh || m instanceof THREE.Sprite || m instanceof THREE.LineSegments)) return
      m.geometry.dispose()
      for (const x of [m.material].flat() as THREE.MeshStandardMaterial[]) { x.map?.dispose(); x.emissiveMap?.dispose(); x.dispose() }
    })
    env.dispose()
    pm.dispose()
    renderer.dispose()
    renderer.domElement.remove()
    delete el.dataset.sceneReady
  }
}
